"""Always-running INKORA lead collector with a persistent /data volume."""
from lead_pipeline import main


if __name__ == "__main__":
    raise SystemExit(main(["--watch", "--state", "/data/progress.sqlite"]))
