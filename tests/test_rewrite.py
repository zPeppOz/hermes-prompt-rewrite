"""Tests for /rewrite: pure logic plus the command flow against a fake ctx.

Run with: python3 -m unittest discover -s tests -t .
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import unittest

PKG = pathlib.Path(__file__).resolve().parents[1]


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "prompt_rewrite_plugin", PKG / "__init__.py", submodule_search_locations=[str(PKG)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["prompt_rewrite_plugin"] = module
    spec.loader.exec_module(module)
    return module


plugin = _load_plugin()
rw = plugin.rewrite


class FakeCtx:
    """Minimal stand-in for the plugin ctx: side turns, choices, settings."""

    def __init__(self, side_answers, picks=None, config=None, cli=None):
        self._answers = list(side_answers)
        self._picks = list(picks or [])
        self._config = dict(config or {})
        self.prompts = []
        self.asked = []
        self.fail_at = set()
        if cli is not None:
            self._manager = type("M", (), {"_cli_ref": cli})()

    def side_question(self, token, prompt, *, timeout=15.0):
        index = len(self.prompts)
        self.prompts.append(prompt)
        if index in self.fail_at:
            self.fail_at.discard(index)
            raise RuntimeError("side turn exploded")
        return self._answers.pop(0) if self._answers else None

    def ask_choice(self, question, choices):
        self.asked.append((question, choices))
        return self._picks.pop(0) if self._picks else None

    def get_config(self, key, default=None):
        return self._config.get(key, default)

    def register_command(self, name, handler, description="", args_hint=""):
        self.registered = (name, handler, description, args_hint)


QUESTIONS_JSON = json.dumps(
    {
        "questions": [
            {
                "header": "Scope",
                "question": "Deve valere solo per i repo personali?",
                "options": [
                    {"label": "Solo personali", "description": "nessun rischio su Addway"},
                    {"label": "Tutti i repo"},
                ],
                "recommended": 0,
            }
        ]
    }
)


class ParseTests(unittest.TestCase):
    def test_reads_a_fenced_answer(self):
        text = "```json\n" + QUESTIONS_JSON + "\n```"
        parsed = rw.parse_questions(text)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["id"], "q1")
        self.assertEqual(parsed[0]["header"], "Scope")
        self.assertEqual(parsed[0]["recommended"], 0)
        self.assertEqual([o["label"] for o in parsed[0]["options"]], ["Solo personali", "Tutti i repo"])

    def test_empty_question_list_is_not_an_error(self):
        self.assertEqual(rw.parse_questions('{"questions": []}'), [])

    def test_unreadable_reply_returns_none(self):
        self.assertIsNone(rw.parse_questions("non riesco"))
        self.assertIsNone(rw.parse_questions('{"domande": []}'))
        self.assertIsNone(rw.parse_questions('{"questions": "nope"}'))

    def test_bad_question_is_dropped_without_losing_the_others(self):
        payload = {
            "questions": [
                {"question": "", "options": ["a", "b"]},
                {"question": "Una sola opzione", "options": ["a"]},
                {"question": "Buona", "options": ["a", "b", "c", "d", "e"]},
            ]
        }
        parsed = rw.parse_questions(json.dumps(payload))
        self.assertEqual([q["question"] for q in parsed], ["Buona"])
        self.assertEqual(len(parsed[0]["options"]), rw.MAX_OPTIONS)
        self.assertIsNone(parsed[0]["recommended"])

    def test_questions_capped_and_recommended_validated(self):
        one = {"question": "Q", "options": ["a", "b"], "recommended": 7}
        parsed = rw.parse_questions(json.dumps({"questions": [one] * 9}))
        self.assertEqual(len(parsed), rw.MAX_QUESTIONS)
        self.assertIsNone(parsed[0]["recommended"])
        self.assertEqual([q["id"] for q in parsed], ["q1", "q2", "q3", "q4"])

    def test_option_strings_and_missing_description(self):
        parsed = rw.parse_questions(json.dumps({"questions": [{"question": "Q", "options": ["a", {"label": "b"}]}]}))
        self.assertEqual(parsed[0]["options"], [{"label": "a"}, {"label": "b"}])


class PromptTests(unittest.TestCase):
    def test_questions_prompt_carries_the_draft(self):
        self.assertIn("<draft>\nbozza\n</draft>", rw.questions_prompt("bozza"))

    def test_rewrite_prompt_lists_decisions(self):
        text = rw.rewrite_prompt("bozza", [{"question": "Q1", "answer": "A1"}])
        self.assertTrue(text.startswith(rw.REWRITE_PROMPT))
        self.assertIn("- Q: Q1\n  A: A1", text)
        self.assertIn("<draft>\nbozza\n</draft>", text)

    def test_rewrite_prompt_without_decisions(self):
        self.assertIn("<decisions>\n(none)\n</decisions>", rw.rewrite_prompt("bozza", []))

    def test_custom_instructions_are_added_after_the_rules(self):
        text = rw.rewrite_prompt("bozza", [], "scrivi in italiano")
        self.assertIn("<custom_instructions>", text)
        self.assertIn("<global>\nscrivi in italiano\n</global>", text)
        self.assertLess(text.index("Stay dense"), text.index("<custom_instructions>"))

    def test_question_labels_mark_the_recommended_option(self):
        question = {
            "options": [{"label": "A", "description": "prima"}, {"label": "B"}],
            "recommended": 1,
        }
        self.assertEqual(rw.choice_labels(question), ["A", "B (Recommended)"])

    def test_description_travels_as_its_own_field(self):
        question = {"question": "Q", "options": [{"label": "A", "description": "prima"}, {"label": "B"}]}
        ctx = FakeCtx([])
        plugin._ask(ctx, question)
        self.assertEqual(ctx.asked[0][1][0], {"value": "A", "label": "A", "description": "prima"})

    def test_clean_rewrite_strips_fences_only(self):
        self.assertEqual(rw.clean_rewrite("```\nCiao\n```"), "Ciao")
        self.assertEqual(rw.clean_rewrite("\n\nCiao\n\n"), "Ciao")
        self.assertEqual(rw.clean_rewrite("```python\nx = 1\n```"), "x = 1")


class RunTests(unittest.TestCase):
    def test_usage_without_a_draft(self):
        self.assertEqual(plugin.run(FakeCtx([]), "  "), rw.USAGE)
        self.assertEqual(plugin.run(FakeCtx([]), "help"), rw.USAGE)

    def test_long_draft_is_refused_before_any_call(self):
        ctx = FakeCtx(["non usata"])
        out = plugin.run(ctx, "x" * (rw.MAX_DRAFT_CHARS + 1), side_question_token="tok")
        self.assertTrue(out.startswith("/rewrite: bozza troppo lunga"))
        self.assertEqual(ctx.prompts, [])

    def test_no_token_explains_what_is_missing(self):
        ctx = FakeCtx([])
        self.assertEqual(plugin.run(ctx, "bozza", side_question_token=None), rw.NO_TOKEN)
        self.assertEqual(ctx.prompts, [])

    def test_happy_path_asks_then_rewrites(self):
        ctx = FakeCtx([QUESTIONS_JSON, "Prompt riscritto"], picks=["Solo personali"])
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            out = plugin.run(ctx, "bozza mia", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertEqual(out, "Prompt riscritto")
        self.assertEqual(len(ctx.prompts), 2)
        self.assertIn("<draft>\nbozza mia\n</draft>", ctx.prompts[0])
        self.assertIn("- Q: Deve valere solo per i repo personali?\n  A: Solo personali", ctx.prompts[1])
        self.assertEqual(ctx.asked[0][0], "Deve valere solo per i repo personali?")
        self.assertEqual(ctx.asked[0][1][0]["value"], "Solo personali")

    def test_no_questions_goes_straight_to_the_rewrite(self):
        ctx = FakeCtx(['{"questions": []}', "Prompt riscritto"])
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            out = plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertEqual(out, "Prompt riscritto")
        self.assertEqual(ctx.asked, [])
        self.assertIn("<decisions>\n(none)\n</decisions>", ctx.prompts[1])

    def test_unreadable_questions_warn_and_continue(self):
        ctx = FakeCtx(["boh", "Prompt riscritto"])
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            out = plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertTrue(out.startswith("/rewrite: risposta sulle domande illeggibile"))
        self.assertTrue(out.endswith("Prompt riscritto"))

    def test_failing_questions_turn_warns_and_continues(self):
        ctx = FakeCtx(["Prompt riscritto"])
        ctx.fail_at = {0}
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            out = plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertTrue(out.startswith("/rewrite: non sono riuscito"))
        self.assertTrue(out.endswith("Prompt riscritto"))

    def test_failing_rewrite_turn_keeps_the_draft(self):
        ctx = FakeCtx(['{"questions": []}'])
        ctx.fail_at = {1}
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            out = plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertTrue(out.endswith("la bozza è rimasta invariata."))

    def test_cancel_keeps_the_draft(self):
        ctx = FakeCtx([QUESTIONS_JSON], picks=[None])
        out = plugin.run(ctx, "bozza", side_question_token="tok1")
        self.assertTrue(out.endswith("/rewrite: annullato; la bozza è rimasta invariata."))
        self.assertEqual(len(ctx.prompts), 1)

    def test_missing_second_lease_is_reported(self):
        ctx = FakeCtx([QUESTIONS_JSON], picks=["Solo personali"])
        original = plugin._second_token
        plugin._second_token = lambda token: None
        try:
            out = plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertTrue(out.endswith("/rewrite: side turn non disponibile per la riscrittura; la bozza è rimasta invariata."))

    def test_empty_rewrite_is_reported(self):
        ctx = FakeCtx(['{"questions": []}', "   "])
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            out = plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertTrue(out.endswith("/rewrite: il modello non ha restituito una riscrittura; la bozza è rimasta invariata."))

    def test_custom_instructions_reach_the_second_prompt(self):
        ctx = FakeCtx(['{"questions": []}', "Prompt"], config={"instructions": "niente elenchi"})
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertIn("<global>\nniente elenchi\n</global>", ctx.prompts[1])

    def test_cli_prefill_gets_the_text_instead_of_the_transcript(self):
        seen = {}

        class Buffer:
            def __init__(self):
                self.text = ""
                self.cursor_position = 0

        class App:
            def __init__(self):
                self.current_buffer = Buffer()
                self.invalidated = 0

            def invalidate(self):
                self.invalidated += 1

        class Cli:
            def __init__(self):
                self._app = App()

            def _prefill_input_buffer(self, text):
                self._app.current_buffer.text = text

        cli = Cli()
        ctx = FakeCtx(['{"questions": []}', "Prompt riscritto"], cli=cli)
        original = plugin._second_token
        plugin._second_token = lambda token: "tok2"
        try:
            out = plugin.run(ctx, "bozza", side_question_token="tok1")
        finally:
            plugin._second_token = original
        self.assertEqual(cli._app.current_buffer.text, "Prompt riscritto")
        self.assertIn("bozza riscritta nel campo di input", out)

    def test_register_wires_the_command(self):
        ctx = FakeCtx([])
        plugin.register(ctx)
        name, handler, description, hint = ctx.registered
        self.assertEqual((name, hint), ("rewrite", "<bozza>"))
        self.assertIn("prompt", description)
        self.assertEqual(handler("", side_question_token=None), rw.USAGE)


if __name__ == "__main__":
    unittest.main()