"""Reuse continuous replay, hard budget, isolated batch and sealed receipts."""
from unittest.mock import patch

from .profile import ARMS, LIMITS, prepare, validate
from experiments.independent_entry_i13 import runner as inherited

verify_row = inherited.verify_row
_RUN_CASE = inherited.run_case
_RUN_ALL = inherited.run_all


async def run_case(args):
    with patch.object(inherited, "validate", validate):
        return await _RUN_CASE(args)


def run_all(args):
    with patch.object(inherited, "validate", validate), patch.object(inherited, "__package__", __package__):
        return _RUN_ALL(args)


def main():
    with patch.multiple(inherited, ARMS=ARMS, LIMITS=LIMITS, prepare=prepare, validate=validate,
            run_case=run_case, run_all=run_all):
        inherited.main()


if __name__ == "__main__":
    main()
