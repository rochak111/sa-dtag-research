"""Validate the persisted SA-DTAG synthetic development dataset."""

from pathlib import Path

from sa_dtag.simulation.validation import (
    DatasetValidationError,
    validate_fixture_dataset,
)


def main():
    root = Path(__file__).resolve().parents[1]

    dataset_dir = (
        root
        / "datasets"
        / "synthetic"
        / "generated"
        / "v1"
    )

    try:
        manifest, bundle = validate_fixture_dataset(
            root,
            dataset_dir,
        )
    except DatasetValidationError as exc:
        print(f"DATASET VALIDATION FAILED: {exc}")
        return 1

    print("===== DATASET VALIDATION =====")
    print("Dataset:", manifest["dataset_id"])
    print("Version:", manifest["dataset_version"])

    print("\n===== VALIDATED RECORDS =====")

    total = 0

    for filename, records in bundle.items():
        print(f"{filename:28} {len(records):3}")
        total += len(records)

    print("Total validated records:", total)

    print("\n===== VALIDATION SUMMARY =====")
    print("Manifest validation: PASSED")
    print("Configuration checksums: PASSED")
    print("Dataset checksums: PASSED")
    print("Schema validation: PASSED")
    print("Referential integrity: PASSED")
    print("Evidence binding: PASSED")
    print("Verification binding: PASSED")
    print("Authorization binding: PASSED")
    print("Transition consistency: PASSED")

    print("\nDATASET VALIDATION SUCCESSFUL")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
