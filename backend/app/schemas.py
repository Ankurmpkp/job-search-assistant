from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class ResumeIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=20, max_length=40_000)


class BulletOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    section: str
    text: str
    skills: list[str]


class ResumeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    text: str
    skills: list[str]
    years_experience: float
    updated_at: datetime
    bullets: list[BulletOut] = []


class TriageIn(BaseModel):
    text: str = Field(min_length=50, max_length=60_000)
    url: str | None = None
    use_llm: bool = True


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    url: str | None
    title: str
    company: str
    location: str
    seniority: str
    remote: bool | None
    min_years: int | None
    must_have: list[str]
    nice_to_have: list[str]
    summary: list[str]
    extracted_by: str
    created_at: datetime


class TriageOut(BaseModel):
    job: JobOut
    cached: bool
    notes: list[str]
    fit: dict


class TailorIn(BaseModel):
    kind: str = Field(pattern="^(bullets|cover_letter)$")
    resume: str | None = None
    regenerate: bool = False


class GenerationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    job_id: int
    kind: str
    output: dict
    warnings: list[str]
    created_at: datetime


class TailorOut(BaseModel):
    generation: GenerationOut
    resume: str
    cost_usd: float
    cache_hit: bool
    downgraded: bool


class ApplicationIn(BaseModel):
    company: str = Field(min_length=1, max_length=256)
    role: str = Field(min_length=1, max_length=256)
    stage: str = "saved"
    job_id: int | None = None
    resume_variant: str | None = None
    notes: str = ""


class ApplicationPatch(BaseModel):
    stage: str | None = None
    note: str = ""
    notes: str | None = None
    snooze_days: int | None = Field(default=None, ge=1, le=60)


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    from_stage: str | None
    to_stage: str
    note: str
    created_at: datetime


class ApplicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    job_id: int | None
    company: str
    role: str
    stage: str
    resume_variant: str | None
    applied_on: date | None
    follow_up_on: date | None
    notes: str
    source: str = "manual"
    external: dict | None = None
    events: list[EventOut] = []


class ChatTurn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=8000)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[ChatTurn] = []


class ChatOut(BaseModel):
    reply: str
    route: str
    gate: str
    cost_usd: float
    model: str | None


class AgentRunIn(BaseModel):
    url: str | None = Field(default=None, max_length=2048)
    text: str | None = Field(default=None, max_length=60000)
    job_id: int | None = None
    allow_cover_letter: bool = True
    auto_apply: bool = False


class AgentRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    job_id: int | None
    status: str
    verdict: str
    summary: str
    steps: list[dict]
    cost_usd: float
    created_at: datetime
    job: JobOut | None = None
    fit: dict | None = None
    generations: dict[str, int] = {}
    application_id: int | None = None
    approval_url: str | None = None
    decision: str = ""


class BulletEdit(BaseModel):
    source_id: int
    text: str = Field(max_length=600)


class BulletsIn(BaseModel):
    bullets: list[BulletEdit] = Field(max_length=40)


class LetterIn(BaseModel):
    letter: str = Field(max_length=6000)


class ReviewMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class RetailorIn(BaseModel):
    kind: str = Field(pattern="^(bullets|cover_letter)$")
    resume: str | None = None


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(apply|skip)$")
    include_letter: bool = True


class RunDetailOut(BaseModel):
    run: AgentRunOut
    job: JobOut | None
    fit: dict | None
    bullets: GenerationOut | None
    cover_letter: GenerationOut | None
    application: ApplicationOut | None
    messages: list[dict]
    resumes: list[str]
