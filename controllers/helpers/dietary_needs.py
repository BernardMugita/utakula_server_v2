"""What a person must not be served, from everything we know about them.

Allergies, restrictions and conditions are saved with the Athlete-0 profile,
which most people do not have. So a plan made in conversation takes both: what
is saved, and what the person said. The two are added together and neither can
cancel the other — a list from the chat never removes a saved allergy.
"""

from dataclasses import dataclass, field
from typing import Iterable

from sqlalchemy.orm import Session

from models.athlete_profile_model import AthleteProfileModel


@dataclass
class DietaryNeeds:
    allergies: list[str] = field(default_factory=list)
    dietary_restrictions: list[str] = field(default_factory=list)
    medical_conditions: list[str] = field(default_factory=list)


def _together(saved: Iterable[str] | None, stated: Iterable[str] | None) -> list[str]:
    return sorted({*(saved or []), *(stated or [])})


def dietary_needs(
    db: Session,
    user_id: str,
    allergies: Iterable[str] | None = None,
    dietary_restrictions: Iterable[str] | None = None,
    medical_conditions: Iterable[str] | None = None,
) -> DietaryNeeds:
    """The saved needs plus the stated ones.

    A failed read is left to raise: no plan is better than one that quietly
    forgot an allergy.
    """
    saved = db.query(AthleteProfileModel).filter(AthleteProfileModel.user_id == user_id).first()
    return DietaryNeeds(
        allergies=_together(saved.allergies if saved else None, allergies),
        dietary_restrictions=_together(
            saved.dietary_restrictions if saved else None, dietary_restrictions
        ),
        medical_conditions=_together(
            saved.medical_conditions if saved else None, medical_conditions
        ),
    )
