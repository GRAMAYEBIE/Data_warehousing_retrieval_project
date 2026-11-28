"""Unit tests of the retention rule (python3 -m pytest, or python3 test_backup.py)."""

from backup import to_keep


def stamp(day: str) -> str:
    return f"{day}T023000Z"


def test_the_seven_latest_copies_are_kept():
    days = [stamp(f"202611{d:02d}") for d in range(1, 21)]
    kept = to_keep(days)
    assert set(days[-7:]) <= kept
    assert stamp("20261113") not in kept  # neither recent nor the latest of its month


def test_the_latest_copy_of_each_of_six_months_is_kept():
    days = [stamp(f"2026{m:02d}{d:02d}") for m in range(1, 12) for d in (1, 15, 28)]
    kept = to_keep(days)
    monthly = {stamp(f"2026{m:02d}28") for m in range(6, 12)}
    assert monthly <= kept
    assert stamp("20260528") not in kept  # the seventh month back is dropped
    assert len(kept) == len(set(days[-7:]) | monthly)


def test_few_copies_are_all_kept():
    days = [stamp("20261127"), stamp("20261128")]
    assert to_keep(days) == set(days)


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("retention tests passed")
