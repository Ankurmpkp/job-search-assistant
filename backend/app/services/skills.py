"""Deterministic skill extraction. No model calls.

A fixed vocabulary with aliases covers the skills that matter for matching. Doing
this in code is free and repeatable, and it lets the model focus on the parts that
really need language understanding.
"""

import re
from functools import lru_cache

# canonical name -> (category, aliases)
SKILLS: dict[str, tuple[str, list[str]]] = {
    # languages
    "Python": ("backend", ["python", "python3"]),
    "Java": ("backend", ["java"]),
    "Go": ("backend", ["golang", "go lang", r"go(?=\s*(?:,|/|\)|and\b|or\b|developer|engineer|services|microservices))"]),
    "JavaScript": ("frontend", ["javascript", "js", "ecmascript"]),
    "TypeScript": ("frontend", ["typescript"]),
    "C#": ("backend", ["c#", "csharp", r"\.net", "dotnet"]),
    "C++": ("backend", ["c\\+\\+", "cpp"]),
    "Kotlin": ("backend", ["kotlin"]),
    "Ruby": ("backend", ["ruby"]),
    "PHP": ("backend", ["php"]),
    "Rust": ("backend", ["rust"]),
    "SQL": ("data", ["sql", "t-sql", "pl/sql"]),
    # backend frameworks
    "Django": ("backend", ["django", "django rest framework", "drf"]),
    "FastAPI": ("backend", ["fastapi"]),
    "Flask": ("backend", ["flask"]),
    "Spring Boot": ("backend", ["spring boot", "spring", "springboot"]),
    "Node.js": ("backend", ["node.js", "nodejs"]),
    "Express": ("backend", ["express.js", "expressjs"]),
    "Rails": ("backend", ["rails", "ruby on rails"]),
    "gRPC": ("backend", ["grpc"]),
    "GraphQL": ("backend", ["graphql"]),
    "REST APIs": ("backend", ["restful", "rest api", "rest apis", "rest services"]),
    "Microservices": ("backend", ["microservices", "microservice"]),
    # frontend
    "Angular": ("frontend", ["angular", "angularjs"]),
    "React": ("frontend", ["react", "react.js", "reactjs"]),
    "Vue": ("frontend", ["vue", "vue.js", "vuejs"]),
    "Next.js": ("frontend", ["next.js", "nextjs"]),
    "HTML/CSS": ("frontend", ["html", "css", "html5", "css3", "sass", "scss"]),
    "Redux": ("frontend", ["redux", "ngrx"]),
    "Tailwind": ("frontend", ["tailwind", "tailwindcss"]),
    # data
    "PostgreSQL": ("data", ["postgresql", "postgres", "psql"]),
    "MySQL": ("data", ["mysql", "mariadb"]),
    "MongoDB": ("data", ["mongodb", "mongo"]),
    "Redis": ("data", ["redis"]),
    "Elasticsearch": ("data", ["elasticsearch", "opensearch"]),
    "Kafka": ("data", ["kafka"]),
    "RabbitMQ": ("data", ["rabbitmq"]),
    "DynamoDB": ("data", ["dynamodb"]),
    # infra
    "Docker": ("infra", ["docker", "containers"]),
    "Kubernetes": ("infra", ["kubernetes", "k8s", "eks", "gke", "aks"]),
    "AWS": ("infra", ["aws", "amazon web services", "ec2", "s3", "lambda"]),
    "GCP": ("infra", ["gcp", "google cloud"]),
    "Azure": ("infra", ["azure"]),
    "Terraform": ("infra", ["terraform"]),
    "CI/CD": ("infra", ["ci/cd", "ci cd", "jenkins", "github actions", "gitlab ci", "continuous integration"]),
    "Linux": ("infra", ["linux", "unix", "bash"]),
    "Observability": ("infra", ["prometheus", "grafana", "datadog", "observability", "opentelemetry"]),
    # practices
    "Testing": ("practice", ["unit testing", "pytest", "junit", "jest", "tdd", "integration tests", "test automation"]),
    "System Design": ("practice", ["system design", "distributed systems", "scalability"]),
    "Agile": ("practice", ["agile", "scrum", "kanban"]),
    "Git": ("practice", ["git"]),
    "OAuth/OIDC": ("practice", ["oauth", "oauth2", "oidc", "openid connect", "keycloak", "jwt"]),
    "WebSockets": ("practice", ["websockets", "websocket", "socket.io"]),
    "LLM APIs": ("practice", ["llm", "llms", "openai", "anthropic", "claude", "generative ai", "genai", "rag"]),
}


@lru_cache
def _patterns() -> list[tuple[str, re.Pattern]]:
    out = []
    for name, (_, aliases) in SKILLS.items():
        alts = "|".join(a if any(ch in a for ch in "\\(?[") else re.escape(a) for a in aliases)
        out.append((name, re.compile(rf"(?<![\w+#.])(?:{alts})(?![\w+#])", re.IGNORECASE)))
    return out


def extract_skills(text: str) -> list[str]:
    found = [name for name, pat in _patterns() if pat.search(text)]
    return sorted(found)


def category(skill: str) -> str:
    return SKILLS.get(skill, ("other", []))[0]


_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years|yrs)", re.IGNORECASE)


def min_years(text: str) -> int | None:
    vals = [int(m.group(1)) for m in _YEARS.finditer(text)]
    vals = [v for v in vals if 0 < v <= 20]
    return min(vals) if vals else None


def seniority(text: str) -> str:
    t = text.lower()
    for level, words in (
        ("principal", ["principal", "staff engineer", "distinguished"]),
        ("lead", ["tech lead", "lead engineer", "engineering lead"]),
        ("senior", ["senior", "sr.", "sr "]),
        ("junior", ["junior", "jr.", "entry level", "entry-level", "new grad", "graduate"]),
    ):
        if any(w in t for w in words):
            return level
    return "mid"


def remote(text: str) -> bool | None:
    t = text.lower()
    if re.search(r"\b(fully remote|remote-first|100% remote|work from anywhere|remote)\b", t):
        if re.search(r"\b(not remote|no remote|on-?site only)\b", t):
            return False
        return True
    if re.search(r"\b(on-?site|in-office|hybrid)\b", t):
        return False
    return None
