from app.services import skills as sk
from app.services.resume import parse_bullets, years_from_text


def test_extract_skills_aliases_and_no_false_positives():
    text = "We use Postgres, k8s and Golang. Experience with ReactJS. Rest of the team is remote. Node.js a plus."
    found = sk.extract_skills(text)
    assert {"PostgreSQL", "Kubernetes", "Go", "React", "Node.js"} <= set(found)
    assert "REST APIs" not in found  # "Rest of the team" is not a skill


def test_go_needs_context():
    assert "Go" not in sk.extract_skills("You will go above and beyond")
    assert "Go" in sk.extract_skills("Backend in Go, Python and SQL")


def test_years_seniority_remote():
    t = "Senior Engineer. 5+ years of experience, ideally 7 years. Fully remote."
    assert sk.min_years(t) == 5
    assert sk.seniority(t) == "senior"
    assert sk.remote(t) is True
    assert sk.remote("This role is hybrid in Austin") is False


def test_parse_bullets_and_years(sample):
    text = sample["resume_backend"]
    bullets = parse_bullets(text)
    assert len(bullets) == 9
    assert bullets[0].section.startswith("Senior Software Engineer")
    assert "Django" in bullets[0].skills
    assert years_from_text(text) == 9.0  # 2018-2021 + 2021-present (Dec 2026), overlap merged
