"""Generate the versioned SA-DTAG synthetic fixture dataset."""

from pathlib import Path

from sa_dtag.simulation.fixtures import write_fixture_dataset


def main():
    repo_root = Path(__file__).resolve().parents[1]

    output_dir = (
        repo_root
        / "datasets"
        / "synthetic"
        / "generated"
        / "v1"
    )

    manifest = write_fixture_dataset(
        repo_root,
        output_dir,
    )

    print("===== SYNTHETIC DATASET =====")
    print("Dataset:", manifest["dataset_id"])
    print("Version:", manifest["dataset_version"])
    print("Purpose:", manifest["purpose"])
    print("Simulation time:", manifest["simulation_time"])
    print("Output directory:", output_dir)

    print("\n===== GENERATED RECORD COUNTS =====")

    for filename, metadata in manifest["files"].items():
        print(f"{filename:28} {metadata['count']:3}")

    print("\n===== DATASET CHECKSUMS =====")

    for filename, metadata in manifest["files"].items():
        print(f"{metadata['sha256']}  {filename}")

    print("\nSynthetic dataset generation completed.")


if __name__ == "__main__":
    main()
