"""Load the sample resumes: `python -m app.seed`."""

from pathlib import Path

from app.db import Base, SessionLocal, engine
from app.services.resume import upsert_resume

SAMPLE = Path(__file__).resolve().parent.parent / "sample"


def main() -> None:
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        for name in ("backend", "fullstack"):
            r = upsert_resume(db, name, (SAMPLE / f"resume_{name}.md").read_text())
            print(f"loaded {r.name}: {len(r.bullets)} bullets, {len(r.skills)} skills")


if __name__ == "__main__":
    main()
