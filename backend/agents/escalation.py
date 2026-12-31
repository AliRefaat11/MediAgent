"""EscalationAgent: utility/rule-based escalation and notification."""
from __future__ import annotations

from backend import db
from backend.agents.base import Agent, DeviceWatch
from backend.protocol import (
    ARRIVED,
    ASK_RESEND_OR_MANUAL,
    CAREGIVER_ACK,
    CAREGIVER_DECISION,
    CONFIRM_WEIGHT,
    CRITICAL,
    CUP_LIFTED,
    DECISION_GIVEN,
    DECISION_MANUAL,
    DELIVERY_STARTED,
    DISPENSER_OFFLINE,
    DISPENSER_STATE,
    DOSE_DONE,
    EMERGENCY_STOP,
    ESCALATION,
    EV_CONFIRMED,
    FAILED,
    FAILURE,
    INFO,
    MISSED,
    NOT_CONFIRMED,
    NOTIFY_CAREGIVER,
    PAST_GRACE,
    RESEND,
    ROBOT_EVENT,
    ROBOT_OFFLINE,
    ROBOT_STATE,
    SCHEDULE_CHANGED,
    TAKEN,
    WARNING,
    new_msg_id,
)


class EscalationAgent(Agent):
    """Escalation & Notification: decides severity, notifies, closes doses.

    Levels (``notify/caregiver``):

    * info: dose dispatched, arrived, taken, schedule changed, device back
      online. No ack needed.
    * warning: delivery or load failed, device offline, emergency stop.
      Needs an ack (``caregiver/ack``).
    * critical: dose not confirmed before the deadline, or missed because of
      the grace window. Needs an ack and is re-sent every
      ``critical_repeat_interval`` until acknowledged.

    It also closes doses: ``failed`` on any ``agents/failure`` and ``missed``
    when the confirmation deadline (which starts at *arrival*) passes. If the
    cup was lifted (``confirmed`` with method ``weight``) but the patient never
    confirmed, the dose is ``taken`` by weight instead, with a warning.

    A dose that failed or was missed also asks the caregiver what to do: a
    critical notification with ``"ask": "resend_or_manual"`` that repeats until
    they answer on ``caregiver/decision`` ("resend": the car goes again;
    "manual": they give it themselves and later mark it "given").
    """

    source = ESCALATION
    DEVICES = {"robot": ROBOT_STATE, "dispenser": DISPENSER_STATE}

    def __init__(self, ctx):
        super().__init__(ctx)
        self.doses = {}
        self.closed = set()
        self.pending_acks = {}
        self.asks = {}             # dose_id -> id of the "resend or give it yourself?" notification
        self.started = ctx.clock.now()
        self.devices = {
            "robot": DeviceWatch(ctx.config.robot_timeout),
            "dispenser": DeviceWatch(ctx.config.dispenser_timeout),
        }
        self.device_online = {"robot": None, "dispenser": None}
        self.robot_estopped = False
        ctx.bus.subscribe(DELIVERY_STARTED, self.on_delivery_started)
        ctx.bus.subscribe(ARRIVED, self.on_arrived)
        ctx.bus.subscribe(DOSE_DONE, self.on_dose_done)
        ctx.bus.subscribe(FAILURE, self.on_failure)
        ctx.bus.subscribe(SCHEDULE_CHANGED, self.on_schedule_changed)
        ctx.bus.subscribe(CAREGIVER_ACK, self.on_ack)
        ctx.bus.subscribe(CAREGIVER_DECISION, self.on_decision)
        ctx.bus.subscribe(RESEND, self.on_resend)
        ctx.bus.subscribe(ROBOT_EVENT, self.on_robot_event)
        ctx.bus.subscribe(ROBOT_STATE, lambda m: self.on_device_state("robot", m))
        ctx.bus.subscribe(DISPENSER_STATE, lambda m: self.on_device_state("dispenser", m))

    # ------------------------------------------------------------ percepts

    def on_delivery_started(self, message):
        dose_id = message.get("dose_id")
        self.doses[dose_id] = {"medication": message.get("medication"), "deadline": None}
        self.notify(INFO, f"{message.get('medication')} dispatched to the patient", dose_id)

    def on_arrived(self, message):
        dose_id = message.get("dose_id")
        dose = self.doses.setdefault(
            dose_id, {"medication": message.get("medication"), "deadline": None}
        )
        dose["deadline"] = self.ctx.clock.now() + self.ctx.config.confirm_timeout
        self.notify(INFO, f"{dose['medication']} arrived; waiting for the patient to confirm", dose_id)

    def on_robot_event(self, message):
        dose = self.doses.get(message.get("dose_id"))
        if dose is not None and message.get("event") == EV_CONFIRMED \
                and message.get("method") in CUP_LIFTED:
            dose["cup_lifted"] = True     # the backup if the patient never confirms

    def on_dose_done(self, message):
        dose_id = message.get("dose_id")
        self.closed.add(dose_id)
        dose = self.doses.pop(dose_id, None)
        medication = dose["medication"] if dose else self._medication(dose_id)
        if message.get("result") == TAKEN and message.get("method") == CONFIRM_WEIGHT:
            self.notify(
                WARNING,
                f"{medication} counted as taken: the cup was lifted, but the patient did not confirm",
                dose_id, reason=NOT_CONFIRMED,
            )
        elif message.get("result") == TAKEN:
            how = " (tray lid opened)" if message.get("method") == "lid" else ""
            self.notify(INFO, f"{medication} taken by the patient{how}", dose_id)
        elif message.get("result") == MISSED and message.get("reason") == PAST_GRACE:
            self._ask(
                f"Dose of {medication} was missed: it was not delivered before the grace window ended.",
                dose_id, PAST_GRACE,
            )

    def on_failure(self, message):
        dose_id = message.get("dose_id")
        reason = message.get("reason")
        if dose_id in self.closed:
            return  # a late failure for a dose that is already closed
        dose = self.doses.pop(dose_id, None)
        medication = dose["medication"] if dose else self._medication(dose_id)
        self.notify(WARNING, f"{medication} delivery failed: {reason}", dose_id, reason=reason)
        self.closed.add(dose_id)
        self.send(DOSE_DONE, {"result": FAILED, "reason": reason}, dose_id)
        self._ask(f"{medication} was not delivered ({reason.replace('_', ' ') if reason else 'failed'}).",
                  dose_id, reason)

    def on_schedule_changed(self, message):
        action = message.get("action", "updated")
        medication = message.get("medication") or "Medication"
        time_hhmm = message.get("time_hhmm")
        detail = f" at {time_hhmm}" if time_hhmm else ""
        if action == "updated" and message.get("enabled") is False:
            action = "updated (disabled)"
        self.notify(INFO, f"Schedule {action}: {medication}{detail}")

    def on_ack(self, message):
        self.pending_acks.pop(message.get("notification_id"), None)

    def on_decision(self, message):
        """The caregiver answered "resend it, or give it yourself?"."""
        dose_id = message.get("dose_id")
        decision = message.get("decision")
        notification_id = self.asks.pop(dose_id, None)
        if notification_id is not None:
            # answered: stop ringing, and mark the question read on every dashboard
            self.pending_acks.pop(notification_id, None)
            self.send(CAREGIVER_ACK, {"notification_id": notification_id}, dose_id)
        medication = self._medication(dose_id)
        if decision == DECISION_MANUAL:
            self.notify(INFO, f"{medication} is left for you to give by hand. The car stays at the dock; "
                              f"mark the dose as given in History once the patient has taken it.", dose_id)
        elif decision == DECISION_GIVEN:
            self.notify(INFO, f"{medication} given by the caregiver", dose_id)
        # "resend": Scheduling answers with agents/resend (on_resend)

    def on_resend(self, message):
        dose_id = message.get("dose_id")
        self.closed.discard(dose_id)      # the dose is live again: its outcome is reported anew
        medication = message.get("medication") or self._medication(dose_id)
        if message.get("double_dose_risk"):
            self.notify(
                WARNING,
                f"Resending {medication} with a NEW pill. The car's cup was empty after it reached "
                f"the patient, so they may already have taken the first one: check before they take it.",
                dose_id, reason="double_dose_risk",
            )
        elif message.get("new_pill"):
            self.notify(INFO, f"Resending {medication}: the cup was empty, so a new pill is dispensed", dose_id)
        else:
            self.notify(INFO, f"Resending {medication} with the pill that is still in the car's cup", dose_id)

    def on_device_state(self, name, message):
        now = self.ctx.clock.now()
        self.devices[name].update(message, now)
        self._check_device(name, now)
        if name == "robot":
            estop = message.get("state") == "EMERGENCY_STOP"
            # An e-stop during a delivery is reported through agents/failure.
            if estop and not self.robot_estopped and message.get("dose_id") is None:
                self.notify(WARNING, "Robot emergency stop pressed", None, reason=EMERGENCY_STOP)
            self.robot_estopped = estop

    # ---------------------------------------------------------------- tick

    def tick(self, now):
        for dose_id, dose in list(self.doses.items()):
            if dose["deadline"] is None or now < dose["deadline"]:
                continue
            self.doses.pop(dose_id)
            self.closed.add(dose_id)
            if dose.get("cup_lifted"):
                # backup: the cup was lifted, so it counts as taken (on_dose_done warns)
                self.send(DOSE_DONE, {"result": TAKEN, "method": CONFIRM_WEIGHT}, dose_id)
                continue
            self.send(DOSE_DONE, {"result": MISSED, "reason": NOT_CONFIRMED}, dose_id)
            self._ask(f"Dose of {dose['medication']} was not confirmed.", dose_id, NOT_CONFIRMED)
        for name in self.devices:
            self._check_device(name, now)
        self._repeat_criticals(now)

    # ------------------------------------------------------------- helpers

    def _check_device(self, name, now):
        watch = self.devices[name]
        online = watch.online(now)
        previous = self.device_online[name]
        if previous is None and not online and now - self.started < watch.timeout:
            return  # still starting up: give the device one heartbeat timeout
        if online == previous:
            return
        self.device_online[name] = online
        label = name.capitalize()
        if not online:
            reason = ROBOT_OFFLINE if name == "robot" else DISPENSER_OFFLINE
            self.notify(WARNING, f"{label} is offline (no heartbeat)", None, reason=reason)
        elif previous is False:
            self.notify(INFO, f"{label} is back online")

    def _repeat_criticals(self, now):
        interval = self.ctx.config.critical_repeat_interval
        for item in self.pending_acks.values():
            if item["level"] != CRITICAL or now < item["next_repeat"]:
                continue
            item["repeat"] += 1
            item["next_repeat"] = now + interval
            self.send(NOTIFY_CAREGIVER, {**item["payload"], "repeat": item["repeat"]},
                      item["payload"]["dose_id"])
            self.send_external({**item["payload"], "repeat": item["repeat"]})

    def _ask(self, what, dose_id, reason):
        """Critical alert that repeats until the caregiver chooses resend or manual."""
        if dose_id is None:
            return
        self.asks[dose_id] = self.notify(
            CRITICAL,
            f"{what} Send the car again, or will you give it yourself?",
            dose_id, reason=reason, ask=ASK_RESEND_OR_MANUAL,
        )

    def notify(self, level, message, dose_id=None, reason=None, ask=None):
        """Publish one caregiver notification and remember it if it needs an ack."""
        now = self.ctx.clock.now()
        payload = {
            "notification_id": new_msg_id(),
            "level": level,
            "message": message,
            "reason": reason,
            "requires_ack": level != INFO,
            "repeat": 0,
            "dose_id": dose_id,
        }
        if ask:
            payload["ask"] = ask
        self.send(NOTIFY_CAREGIVER, payload, dose_id)
        if level != INFO:
            self.pending_acks[payload["notification_id"]] = {
                "level": level,
                "payload": payload,
                "repeat": 0,
                "next_repeat": now + self.ctx.config.critical_repeat_interval,
            }
        self.send_external(payload)
        return payload["notification_id"]

    def send_external(self, payload):
        """Hook for a real channel (Telegram, e-mail). Not wired up yet."""

    def _medication(self, dose_id):
        dose = db.get_dose(self.ctx.db, dose_id) if dose_id is not None else None
        return dose["medication"] if dose else "Dose"
