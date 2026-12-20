"""Navigator: the Delivery Agent's link to the car (mapping, search, docking).

``contract`` is the single source of truth for the messages between the
laptop and the car firmware. ``Navigator`` runs navigation jobs; the plan it
runs is still the ``SkeletonPlan`` stand-in.
"""
from backend.navigator.navigator import Navigator, SkeletonPlan

__all__ = ["Navigator", "SkeletonPlan"]
