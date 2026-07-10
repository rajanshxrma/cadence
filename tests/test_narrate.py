"""Real tests for narrate.py -- exercised via dependency injection
(llm_factory) so both the success path and every real failure mode
(package unavailable, generation error, empty response) are tested
without depending on Apple Intelligence actually being available on the
machine running the suite. See narrate.py's module docstring: on this
exact dev machine, the real on-device call currently fails with a real
macOS 27 beta ML-subsystem error -- these tests don't depend on that
being fixed."""

from cadence import digest, narrate, store


class _FakeResult:
    def __init__(self, content: str):
        self.content = content


def test_narrate_digest_success_path():
    def fake_factory():
        class FakeLLM:
            def invoke(self, text):
                return _FakeResult("Your recovery averaged 70% this week.")

        return FakeLLM()

    result = narrate.narrate_digest("# some digest", llm_factory=fake_factory)
    assert result == "Your recovery averaged 70% this week."


def test_narrate_digest_returns_none_when_import_fails():
    def fake_factory():
        raise ImportError("langchain_apple_foundation_models not installed")

    assert narrate.narrate_digest("# some digest", llm_factory=fake_factory) is None


def test_narrate_digest_returns_none_on_generation_error():
    """Mirrors the real, confirmed failure mode on this dev machine: the
    on-device call raises rather than returning cleanly."""

    def fake_factory():
        class FailingLLM:
            def invoke(self, text):
                raise RuntimeError("com.apple.SensitiveContentAnalysisML error 15")

        return FailingLLM()

    assert narrate.narrate_digest("# some digest", llm_factory=fake_factory) is None


def test_narrate_digest_returns_none_on_empty_response():
    def fake_factory():
        class EmptyLLM:
            def invoke(self, text):
                return _FakeResult("   ")

        return EmptyLLM()

    assert narrate.narrate_digest("# some digest", llm_factory=fake_factory) is None


def test_insert_narration_places_text_after_title():
    digest_md = "# cadence health digest -- 2026-07-10\n\n**Sleep:** 8h avg."
    result = narrate.insert_narration(digest_md, "Your sleep looked solid this week.")
    lines = result.split("\n")
    assert lines[0] == "# cadence health digest -- 2026-07-10"
    assert "Your sleep looked solid this week." in result
    assert "**Sleep:** 8h avg." in result
    # narration must come BEFORE the structured facts, not after
    assert result.index("Your sleep looked solid") < result.index("**Sleep:**")


def test_write_digest_without_narrate_flag_is_unaffected(isolated_db, tmp_path):
    """narrate=False (the default) must produce byte-identical output to
    the pre-Phase-D behavior -- no accidental import, no stray note."""
    ai_brain = tmp_path / "ai-brain"
    path = digest.write_digest(isolated_db, ai_brain_path=ai_brain)
    content = path.read_text()
    assert "narration" not in content.lower()


def test_write_digest_with_narrate_true_but_unavailable_adds_honest_note(isolated_db, tmp_path, monkeypatch):
    """Simulates the real, current state of this dev machine: narration
    requested, but unavailable -- must fall back cleanly with an honest
    note, not crash or silently drop content."""
    import cadence.narrate as narrate_module

    monkeypatch.setattr(narrate_module, "narrate_digest", lambda text, llm_factory=None: None)

    ai_brain = tmp_path / "ai-brain"
    path = digest.write_digest(isolated_db, ai_brain_path=ai_brain, narrate=True)
    content = path.read_text()
    assert "narration was requested but unavailable" in content
    assert "**Sleep:**" in content  # the real digest content is still fully present


def test_write_digest_with_narrate_true_and_available_inserts_prose(isolated_db, tmp_path, monkeypatch):
    import cadence.narrate as narrate_module

    monkeypatch.setattr(
        narrate_module, "narrate_digest", lambda text, llm_factory=None: "This week you slept well overall."
    )

    ai_brain = tmp_path / "ai-brain"
    path = digest.write_digest(isolated_db, ai_brain_path=ai_brain, narrate=True)
    content = path.read_text()
    assert "This week you slept well overall." in content
    assert "unavailable" not in content
