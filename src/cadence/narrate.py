"""On-device narration for the weekly digest -- turns the structured
markdown digest into 2-3 paragraphs of natural-language prose, generated
entirely on-device via rajan's own `langchain-apple-foundation-models`
provider. This is the piece that closes the portfolio loop for real: repo
1 of this whole body of work (the LangChain provider itself) becomes the
insight engine for repo N (this health system), not just cited as prior
art.

Optional and fully isolated: this is the ONLY module in cadence that
imports `langchain_apple_foundation_models` (an optional dependency --
see pyproject.toml's `narrate` extra). Every other module works with zero
dependency on Apple Intelligence. If it's unavailable for any reason --
not installed, Apple Intelligence not enabled, or (confirmed real on the
dev machine, 2026-07-10) a macOS 27 beta ML-subsystem error
(`com.apple.SensitiveContentAnalysisML error 15`, observed twice, then
absent on a later attempt -- genuinely intermittent on this beta OS, not
permanently broken) -- `narrate_digest()` returns None and the caller
falls back to the plain structured digest, which is always the complete,
honest, fully functional output on its own. Narration is a bonus layer,
never something the rest of cadence depends on to work.

REAL BUG FOUND AND FIXED, 2026-07-10, via live testing on this machine:
the first working version of _NARRATION_INSTRUCTIONS produced a real
hallucination on a real run -- given a digest whose baseline section
plainly showed real numbers (recovery score 72.7±21.3%, n=23), the model
still wrote "There isn't enough data to compare your recovery score to
your 30-day baseline," a claim flatly contradicted by its own input. This
is the same class of bug already documented in this portfolio (lantern's
README: "Narration hallucination" -- the on-device model inventing detail
not present in its actual input). Fixed by making the instructions
explicit about what "not enough data" is allowed to mean: only report it
when that exact phrasing appears in the input, and treat any section with
a real mean/±/n as proof the data exists. Verified across 3 consecutive
real generations post-fix -- zero hallucinated insufficiency claims,
every number reproduced verbatim. Not proof it can never recur (prompting
alone never fully eliminates hallucination), which is exactly why the
structured, deterministic digest content is ALWAYS kept alongside the
narration (see digest.py's insert_narration call site) rather than
replaced by it -- a reader can always cross-check the prose against the
real numbers sitting right below it.
"""

from __future__ import annotations

from typing import Callable

_NARRATION_INSTRUCTIONS = (
    "You are summarizing a personal weekly health/activity digest into 2-3 short, "
    "plain-spoken paragraphs. Use ONLY the facts given below -- do not invent, "
    "estimate, or add any detail not explicitly present in the input. Every number "
    "you state must be copyable verbatim from the input text. Do NOT claim data is "
    "missing, insufficient, or unavailable for any section unless the exact phrase "
    "'not enough' or 'no data' literally appears in that section of the input -- if "
    "a section shows real numbers (including a baseline with a mean, a ±, and an "
    "n=), that means the data EXISTS and must be reported as a fact, not called "
    "insufficient. Write in second person (\"your recovery averaged...\"), no "
    "headers, no bullet points, no medical advice or diagnosis -- purely a "
    "plain-language restatement of the numbers already given."
)


def _default_llm_factory():
    from langchain_apple_foundation_models import ChatAppleFoundationModels

    return ChatAppleFoundationModels(instructions=_NARRATION_INSTRUCTIONS)


def narrate_digest(digest_markdown: str, llm_factory: Callable[[], object] | None = None) -> str | None:
    """Returns a narrated version of the digest, or None if on-device
    generation isn't available right now for any reason. Never raises --
    a narration failure must never break `cadence digest`.

    `llm_factory` defaults to the real on-device model; tests inject a
    fake one so both the success and every failure path (package missing,
    generation error, empty response) are exercisable without depending
    on Apple Intelligence actually being available in CI or on a flaky
    beta OS."""
    factory = llm_factory or _default_llm_factory
    try:
        llm = factory()
        result = llm.invoke(digest_markdown)
        text = result.content if hasattr(result, "content") else str(result)
        if not text or not text.strip():
            return None
        return text.strip()
    except Exception:
        return None


def insert_narration(digest_markdown: str, narration: str) -> str:
    """Inserts the narration as a paragraph right after the digest's H1
    title, before the structured facts -- pure string manipulation, kept
    separate from narrate_digest() so it's trivially testable on its own."""
    lines = digest_markdown.split("\n")
    title = lines[0]
    rest = "\n".join(lines[1:]).lstrip("\n")
    return f"{title}\n\n{narration}\n\n{rest}"
