from app.db.repositories import ProfileRepository, StateRepository
from app.models.profile import ParsedResume
from tests.conftest import OWNER_CHAT_ID
from tests.fakes import FakeDB

PARSED = ParsedResume(
    name="Asha Verma",
    total_experience_years=3.3,
    primary_roles=["Full Stack Developer"],
    skills=["Node.js", "React"],
    keywords=["MERN"],
    preferred_locations=[],
)


async def test_set_experience_creates_profile_with_defaults():
    repo = ProfileRepository(FakeDB())
    profile = await repo.set_experience(OWNER_CHAT_ID, 3)
    assert profile.total_experience_years == 3
    assert (profile.min_exp, profile.max_exp) == (2, 4)
    assert profile.skills == []
    assert profile.alerts_enabled is True
    assert (await repo.get()).total_experience_years == 3


async def test_new_resume_keeps_manual_locations_when_resume_has_none():
    repo = ProfileRepository(FakeDB())
    await repo.set_locations(OWNER_CHAT_ID, ["Kolkata", "Remote"])
    profile = await repo.save_parsed(OWNER_CHAT_ID, PARSED, "file-1", "sha-1")
    assert profile.preferred_locations == ["Kolkata", "Remote"]
    assert profile.primary_roles == ["Full Stack Developer"]
    assert profile.resume_sha256 == "sha-1"
    assert (profile.min_exp, profile.max_exp) == (2, 4)


async def test_set_roles_replaces_only_roles():
    repo = ProfileRepository(FakeDB())
    await repo.save_parsed(OWNER_CHAT_ID, PARSED, "file-1", "sha-1")
    profile = await repo.set_roles(OWNER_CHAT_ID, ["Backend Developer"])
    assert profile.primary_roles == ["Backend Developer"]
    assert profile.skills == ["Node.js", "React"]


async def test_state_daily_counter_and_values():
    state = StateRepository(FakeDB())
    assert await state.increment_daily("ai_calls", "2026-12-08") == 1
    assert await state.increment_daily("ai_calls", "2026-12-08") == 2
    assert await state.increment_daily("ai_calls", "2026-12-09") == 1
    assert await state.get("last_imap_uid") is None
    await state.set("last_imap_uid", 42)
    assert await state.get("last_imap_uid") == 42
