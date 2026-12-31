"""Navigator: the Delivery Agent's link to the car (mapping, search, docking).

``contract`` is the single source of truth for the messages between the
laptop and the car firmware. ``Navigator`` runs navigation jobs. The plan it
runs is ``SkeletonPlan`` (a fixed route, for tests and the FakeCar) or
``DeliveryPlan`` (the real map-and-face search ported from the Webots project).
"""
from backend.navigator.navigator import Navigator, SkeletonPlan
from backend.navigator.plan import DeliveryPlan
from backend.navigator.real_car import RealCarPlan

__all__ = ["DeliveryPlan", "Navigator", "RealCarPlan", "SkeletonPlan"]
