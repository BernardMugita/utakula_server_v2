"""Every relationship must resolve on the app's own import path.

SQLAlchemy resolves a relationship named by string out of the declarative
registry, and a class joins that registry only when its module is imported.
Resolution happens when mappers configure — the first query of the process, not
import time.

That combination fails in a way nothing else catches. A model registered in
`alembic/env.py` migrates cleanly and a test importing the class directly
passes, while the app still dies on its first query with InvalidRequestError.
Both of those held true for `FoodIngredientModel`, which is why this file
exists.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"

# Modules defining tables. `models.py` holds only Base, and `__init__` is the
# thing under test.
MODEL_MODULES = sorted(
    path.stem
    for path in MODELS.glob("*.py")
    if path.stem not in {"__init__", "models"}
)


def configures(statement: str) -> subprocess.CompletedProcess:
    """Configure mappers in a fresh interpreter.

    In-process this cannot be tested honestly: imports accumulate across a
    pytest session, and `configure_mappers` caches its failure, so one broken
    case makes every later one look broken too. A subprocess is the only way to
    ask what a single import really brings with it.
    """
    return subprocess.run(
        [
            sys.executable,
            "-c",
            f"{statement}\n"
            "from sqlalchemy.orm import configure_mappers\n"
            "configure_mappers()\n",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


def test_the_package_alone_leaves_a_working_registry():
    """`import models` is the weakest import the app makes — importing any
    submodule runs it first — so if the registry is whole after this, it is
    whole for every heavier path."""
    result = configures("import models")

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("module", MODEL_MODULES)
def test_importing_one_model_alone_leaves_a_working_registry(module):
    """Controllers import the model they need and nothing more. `MembershipModel`
    and `SubscriptionModel` name each other and neither was registered, so
    `scripts/seed_memberships.py` would have died on its first query."""
    result = configures(f"import models.{module}")

    assert result.returncode == 0, result.stderr


def test_every_model_module_is_registered_by_the_package():
    """The check that stops the next one being missed. A new model file is easy
    to add and easy to forget here, and forgetting costs a runtime error in an
    unrelated request rather than anything at import."""
    registered = (MODELS / "__init__.py").read_text()

    missing = [m for m in MODEL_MODULES if f"from .{m} import" not in registered]

    assert not missing, f"not imported by models/__init__.py: {missing}"
