"""What a person must not be served, from everything we know about them.

There is what they saved (``DietaryProfileModel``, which anyone can have) and
what they say as they ask for something. The two are added together and neither
can cancel the other: a list sent with a request never removes a saved allergy.
"""

from dataclasses import dataclass, field
from typing import Iterable

from sqlalchemy.orm import Session

from models.dietary_profile_model import DietaryProfileModel

FIELDS = ("allergies", "dietary_restrictions", "medical_conditions")


@dataclass
class DietaryNeeds:
    allergies: list[str] = field(default_factory=list)
    dietary_restrictions: list[str] = field(default_factory=list)
    medical_conditions: list[str] = field(default_factory=list)


def _together(saved: Iterable[str] | None, stated: Iterable[str] | None) -> list[str]:
    return sorted({*(saved or []), *(stated or [])})


def saved_needs(db: Session, user_id: str) -> DietaryNeeds:
    """A failed read is left to raise: no plan is better than one that quietly
    forgot an allergy."""
    row = db.get(DietaryProfileModel, str(user_id))
    if row is None:
        return DietaryNeeds()
    return DietaryNeeds(**{name: list(getattr(row, name) or []) for name in FIELDS})


def dietary_needs(
    db: Session,
    user_id: str,
    allergies: Iterable[str] | None = None,
    dietary_restrictions: Iterable[str] | None = None,
    medical_conditions: Iterable[str] | None = None,
) -> DietaryNeeds:
    """The saved needs plus the stated ones."""
    saved = saved_needs(db, user_id)
    return DietaryNeeds(
        allergies=_together(saved.allergies, allergies),
        dietary_restrictions=_together(saved.dietary_restrictions, dietary_restrictions),
        medical_conditions=_together(saved.medical_conditions, medical_conditions),
    )


def save_needs(db: Session, user_id: str, *, add: bool = False, **lists: Iterable[str]) -> None:
    """Store the lists given and leave the others as they are.

    ``add`` keeps what was there too. Does not commit.
    """
    row = db.get(DietaryProfileModel, str(user_id))
    if row is None:
        row = DietaryProfileModel(user_id=str(user_id), **{name: [] for name in FIELDS})
        db.add(row)
    for name, values in lists.items():
        if name not in FIELDS:
            raise ValueError(f"{name} is not part of a dietary profile")
        setattr(row, name, _together(getattr(row, name) if add else None, values))
