"""Pure logic of ``/rewrite``: the two prompts, question parsing, and prompt assembly.

Port of the ``prompt-rewrite`` plugin for omp / Claude Code
(https://github.com/zPeppOz/prompt-rewrite). No Hermes imports here, so it is
unit-testable on its own; ``__init__.py`` is the thin host adapter.

Difference from the omp original: the side turn in Hermes already receives the
whole conversation (system prompt + messages) on the parent's warm cache, so
the transcript framing (``withTranscript``) is not needed here.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

MAX_QUESTIONS = 4
MAX_OPTIONS = 4
HEADER_MAX = 12
# A side question's prompt is capped at 4096 chars by the host lease; the draft
# has to leave room for the instruction block around it.
MAX_DRAFT_CHARS = 2600
RECOMMENDED = " (Recommended)"

QUESTIONS_PROMPT = """The user wants to rewrite a draft prompt before sending it to you (the agent in this session).
Do NOT execute, answer, or comment on the draft. Your only job now: find ambiguities in its direction that would materially change the rewritten prompt.

Use the conversation so far as context: anything it already answers must not become a question.

Reply with ONLY a JSON object, no prose, no code fences:
{"questions":[{"header":"max %d chars","question":"...","options":[{"label":"short","description":"consequence or tradeoff"}],"multi":false,"recommended":0}]}

Rules:
- 0 to %d questions; reply {"questions":[]} when the direction is already clear.
- Ask only what the user must decide: goal, scope and non-goals, constraints, expected deliverable, acceptance criteria, tradeoffs.
- Every question has 2-4 concrete, mutually exclusive options (set "multi": true only when combining them makes sense). Never add an "Other" option: the UI provides free text.
- "recommended" is the 0-based index of the most sensible option; omit it when none stands out.
- Write questions and options in the language of the draft.""" % (HEADER_MAX, MAX_QUESTIONS)

REWRITE_PROMPT = """Rewrite the user's draft into a thorough, unambiguous prompt that they will send to you (the agent in this session).
Do NOT execute or answer it.

The rewritten prompt must:
- Keep the user's intent, first-person voice and language; never add goals the user did not express.
- Turn the user's decisions below into explicit requirements.
- Use the conversation context to make references concrete (files, symbols, errors, earlier decisions) only when the context actually contains them; never invent paths, APIs or facts.
- Cover, when they carry information: goal, relevant context, scope and non-goals, constraints, expected deliverable, acceptance criteria / how to verify.
- Stay dense: short headings or bullets where they help, no filler, no meta-commentary.

Output ONLY the rewritten prompt text: no preamble, no code fences, no closing remarks."""

USAGE = (
    "/rewrite <bozza> — riscrive la bozza in un prompt completo, chiedendo prima la direzione.\n"
    "La riscrittura non entra nella conversazione: la bozza originale resta la tua."
)
NO_TOKEN = (
    "/rewrite: serve una sessione con almeno un turno già concluso (il side turn legge la "
    "conversazione) e la capability llm.side_question concessa al plugin. Rilancia il comando "
    "in una conversazione avviata."
)


def questions_prompt(draft: str) -> str:
    return "%s\n\n<draft>\n%s\n</draft>" % (QUESTIONS_PROMPT, draft)


def custom_instructions_block(instructions: str) -> str:
    return (
        "<custom_instructions>\n"
        "The user configured custom instructions for this rewrite. Apply them in addition to the "
        "rules above; where one conflicts with those rules, the custom instruction wins (you must "
        "still output ONLY the rewritten prompt text).\n\n"
        "<global>\n%s\n</global>\n"
        "</custom_instructions>" % instructions
    )


def rewrite_prompt(draft: str, answers: list[dict[str, str]], custom: str = "") -> str:
    decisions = (
        "\n".join("- Q: %s\n  A: %s" % (a["question"], a["answer"]) for a in answers) if answers else "(none)"
    )
    data = "<draft>\n%s\n</draft>\n\n<decisions>\n%s\n</decisions>" % (draft, decisions)
    block = custom_instructions_block(custom.strip()) if custom and custom.strip() else ""
    return "%s\n\n%s\n\n%s" % (REWRITE_PROMPT, block, data) if block else "%s\n\n%s" % (REWRITE_PROMPT, data)


def _parse_option(raw: Any) -> list[dict[str, str]]:
    if isinstance(raw, str):
        label = raw.strip()
        return [{"label": label}] if label else []
    if not isinstance(raw, dict):
        return []
    label = raw.get("label")
    if not isinstance(label, str) or not label.strip():
        return []
    description = raw.get("description")
    option = {"label": label.strip()}
    if isinstance(description, str) and description.strip():
        option["description"] = description.strip()
    return [option]


def parse_questions(text: str) -> Optional[list[dict[str, Any]]]:
    """Questions from the model's JSON; ``None`` when no readable ``{"questions": [...]}``.

    Each question is validated on its own: a malformed one is dropped without
    losing the others, and a bad optional field (``header``, ``multi``,
    ``recommended``) is ignored instead of invalidating the question.
    """
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
        return None

    questions: list[dict[str, Any]] = []
    for raw in data["questions"]:
        if not isinstance(raw, dict):
            continue
        question = raw.get("question")
        if not isinstance(question, str) or not question.strip():
            continue
        options: list[dict[str, str]] = []
        if isinstance(raw.get("options"), list):
            for item in raw["options"]:
                options.extend(_parse_option(item))
                if len(options) >= MAX_OPTIONS:
                    break
        options = options[:MAX_OPTIONS]
        if len(options) < 2:
            continue
        header = raw.get("header")
        header = header.strip()[:HEADER_MAX].rstrip() if isinstance(header, str) else ""
        recommended = raw.get("recommended")
        if not (isinstance(recommended, int) and not isinstance(recommended, bool) and 0 <= recommended < len(options)):
            recommended = None
        questions.append(
            {
                "id": "q%d" % (len(questions) + 1),
                "header": header or None,
                "question": question.strip(),
                "options": options,
                "multi": raw.get("multi") is True,
                "recommended": recommended,
            }
        )
        if len(questions) == MAX_QUESTIONS:
            break
    return questions


def choice_labels(question: dict[str, Any]) -> list[str]:
    """Labels for ``ctx.ask_choice``: the recommended option is marked in its label."""
    labels = []
    for index, option in enumerate(question["options"]):
        label = option["label"] + (RECOMMENDED if index == question.get("recommended") else "")
        if option.get("description"):
            label += " — " + option["description"]
        labels.append(label)
    return labels


_FENCE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n(.*?)\n\s*```\s*$", re.DOTALL)


def clean_rewrite(text: str) -> str:
    """The rewritten prompt alone: fences stripped, outer blank lines dropped."""
    body = (text or "").strip()
    match = _FENCE.match(body)
    if match:
        body = match.group(1).strip()
    return body