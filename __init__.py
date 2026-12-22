"""``/rewrite`` for Hermes: host adapter around :mod:`rewrite`.

Port of the ``prompt-rewrite`` plugin for omp / Claude Code. The rewrite runs as
two side requests on the session's own agent (``ctx.side_question``): the model
reads the draft plus the conversation, asks up to four direction questions
(answered through the surface's own clarify panel, ``ctx.ask_choice``) and then
returns the rewritten prompt. Nothing is written to the transcript, and the
result is handed back for the prompt box:
the classic CLI pre-fills its input buffer, the Desktop half writes the draft
(``desktop/plugin.js``), every other surface prints it.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from .rewrite import (
    MAX_DRAFT_CHARS,
    NO_TOKEN,
    USAGE,
    choice_labels,
    clean_rewrite,
    parse_questions,
    questions_prompt,
    rewrite_prompt,
)

logger = logging.getLogger(__name__)

SIDE_TIMEOUT = 60.0
CONFIRM_PREFIX = "/rewrite:"



def _prefill_composer(ctx: Any, text: str) -> bool:
    """Put *text* in the classic CLI's input buffer; ``False`` on any other surface.

    The only supported way to leave text in a CLI prompt box is the CLI's own
    buffer (``/undo`` uses the same helper). Guarded end to end: a missing app
    (TUI, desktop, gateway, a headless run) just means the caller prints instead.
    """
    try:
        cli = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
        app = getattr(cli, "_app", None)
        prefill = getattr(cli, "_prefill_input_buffer", None)
        if app is None or not callable(prefill):
            return False
        prefill(text)
        return True
    except Exception:  # health: allow BLE001 -- an unavailable buffer is never a failed rewrite
        logger.debug("prompt-rewrite: composer prefill unavailable", exc_info=True)
        return False


def _read_custom_instructions(ctx: Any) -> str:
    try:
        value = ctx.get_config("instructions", default="")
    except Exception:  # health: allow BLE001 -- settings are optional
        return ""
    return value.strip() if isinstance(value, str) else ""


def _ask(ctx: Any, question: dict) -> Optional[str]:
    """Ask one direction question; the picked option label, or ``None`` when cancelled."""
    choices = []
    for option, label in zip(question["options"], choice_labels(question)):
        choice = {"value": option["label"], "label": label}
        description = option.get("description")
        # Some models repeat the description inside the label; the picker would
        # print it twice, so it stays only in the label then.
        if description and description.rstrip(" .;:") not in option["label"]:
            choice["description"] = description
        choices.append(choice)
    logger.debug("prompt-rewrite: asking %r", choices)
    try:
        return ctx.ask_choice(question["question"], choices)
    except Exception:  # health: allow BLE001 -- a broken picker must not swallow the draft
        logger.warning("prompt-rewrite: ask_choice failed", exc_info=True)
        return None


def _second_token(parent: Any) -> Optional[str]:
    """A fresh lease for the rewrite request (one lease buys one side request).

    The command's own token is spent on the questions; the agent behind it is
    read *before* that spend (``lease_parent`` on a spent token is ``None``), and
    the second lease replays the same finished turn.
    """
    from agent.side_question_lease import issue_command_token

    return None if parent is None else issue_command_token(parent)


def _line(notes: list[str], message: str) -> str:
    return "\n".join([*notes, "%s %s" % (CONFIRM_PREFIX, message)])


def run(ctx: Any, raw_args: str, side_question_token: Optional[str] = None) -> str:
    draft = (raw_args or "").strip()
    if not draft or draft.lower() in {"help", "-h", "--help"}:
        return USAGE
    if len(draft) > MAX_DRAFT_CHARS:
        return _line(
            [],
            "bozza troppo lunga (%d caratteri, massimo %d): accorciala e riprova."
            % (len(draft), MAX_DRAFT_CHARS),
        )
    if not side_question_token:
        return NO_TOKEN

    parent = None
    try:
        from agent.side_question_lease import lease_parent

        parent = lease_parent(side_question_token)
    except Exception:  # health: allow BLE001 -- the questions still run, only the rewrite needs it
        logger.warning("prompt-rewrite: could not read the session agent behind the lease", exc_info=True)

    notes: list[str] = []
    questions: list[dict] = []
    try:
        raw = ctx.side_question(side_question_token, questions_prompt(draft), timeout=SIDE_TIMEOUT)
    except Exception:  # health: allow BLE001 -- the rewrite continues without questions
        logger.warning("prompt-rewrite: questions side turn failed", exc_info=True)
        raw = None
    if raw is None:
        notes.append(
            "%s non sono riuscito a leggere le domande di direzione; riscrivo senza domande." % CONFIRM_PREFIX
        )
    else:
        parsed = parse_questions(raw)
        if parsed is None:
            notes.append("%s risposta sulle domande illeggibile; riscrivo senza domande." % CONFIRM_PREFIX)
        else:
            questions = parsed

    answers: list[dict[str, str]] = []
    for question in questions:
        picked = _ask(ctx, question)
        if picked is None:
            return _line(notes, "annullato; la bozza è rimasta invariata.")
        answers.append({"question": question["question"], "answer": picked})

    try:
        token = _second_token(parent)
    except Exception:  # health: allow BLE001 -- report, never raise into the surface
        logger.warning("prompt-rewrite: could not lease the rewrite request", exc_info=True)
        token = None
    if not token:
        return _line(notes, "side turn non disponibile per la riscrittura; la bozza è rimasta invariata.")

    try:
        rewritten = ctx.side_question(
            token, rewrite_prompt(draft, answers, _read_custom_instructions(ctx)), timeout=SIDE_TIMEOUT
        )
    except Exception:  # health: allow BLE001 -- surface a message, keep the draft
        logger.warning("prompt-rewrite: rewrite side turn failed", exc_info=True)
        rewritten = None
    text = clean_rewrite(rewritten or "")
    if not text:
        return _line(notes, "il modello non ha restituito una riscrittura; la bozza è rimasta invariata.")

    if _prefill_composer(ctx, text):
        return _line(notes, "bozza riscritta nel campo di input: rileggila e premi Invio.")
    return "\n".join([*notes, text]) if notes else text


def register(ctx: Any) -> None:
    def handler(raw_args, side_question_token=None, **_context):
        return run(ctx, raw_args, side_question_token=side_question_token)

    ctx.register_command(
        "rewrite",
        handler=handler,
        description="Riscrive una bozza di prompt in un prompt completo, chiedendo prima la direzione.",
        args_hint="<bozza>",
    )