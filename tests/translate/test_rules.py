import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from noetis.app import config
from noetis.library.store import Workspace, write_json_atomic
from noetis.translate import providers, rules, selection


class TranslationRulesTest(unittest.TestCase):
    def test_parse_text_supports_keep_original_and_custom_targets(self):
        parsed = rules.parse_text(
            "# comment\n"
            "Transformer\n"
            "flow matching = 流匹配\n"
            "DAgger -> DAgger\n"
            "rollout => 轨迹展开\n"
        )
        self.assertEqual(
            [(r["source"], r["target"]) for r in parsed],
            [
                ("Transformer", "Transformer"),
                ("flow matching", "流匹配"),
                ("DAgger", "DAgger"),
                ("rollout", "轨迹展开"),
            ],
        )

    def test_protect_and_restore_respects_boundaries_longest_match_and_case(self):
        cfg = {
            "enabled": True,
            "rules": [
                {"source": "Training", "target": "训练", "case_sensitive": False, "enabled": True},
                {"source": "Test-Time Training", "target": "Test-Time Training", "case_sensitive": False, "enabled": True},
                {"source": "Transformer", "target": "Transformer", "case_sensitive": False, "enabled": True},
                {"source": "cat", "target": "猫", "case_sensitive": False, "enabled": True},
                {"source": "TTT", "target": "TTT", "case_sensitive": True, "enabled": True},
                {"source": "disabled_term", "target": "X", "case_sensitive": False, "enabled": False},
            ],
        }
        text = "A transformer-based RoboTTT concatenates Test-Time Training with TTT and disabled_term."
        protected, tokens = rules.protect(text, cfg)
        self.assertIn("RoboTTT", protected)
        self.assertIn("concatenates", protected)
        self.assertIn("disabled_term", protected)
        self.assertNotIn("transformer", protected.lower())
        self.assertNotIn("Test-Time Training", protected)
        # Simulate MT engine returning Chinese with lowercased placeholders.
        fake_mt = f"基于{tokens[1][0].lower()}的 RoboTTT 将 {tokens[0][0]} 与 {tokens[2][0].lower()} 拼接。"
        restored = rules.restore(fake_mt, tokens)
        self.assertEqual(restored, "基于Transformer的 RoboTTT 将 Test-Time Training 与 TTT 拼接。")

    def test_selection_translate_applies_rules_for_mt_and_exact_short_circuit(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            ws = Workspace(home / "paper1")
            ws.root.mkdir(parents=True)
            write_json_atomic(ws.paper_path, {"blocks": []})
            with patch.object(config, "HOME", home), \
                 patch.object(config, "load", return_value={"selection_translation": {"provider": "baidu"}}):
                rules.save({
                    "enabled": True,
                    "rules": [
                        {"source": "Transformer", "target": "Transformer"},
                        {"source": "flow matching", "target": "流匹配"},
                    ],
                })
                # Exact single-term match returns immediately without invoking MT provider.
                with patch.object(providers, "translate") as mt_call:
                    res = selection.translate(ws, {"text": "transformer"})
                self.assertEqual(res["translation"], "Transformer")
                self.assertTrue(res["rule_matched"])
                mt_call.assert_not_called()

                # Sentence translation protects terms before MT and restores after.
                seen = []

                def fake_mt(text, *_args, **_kwargs):
                    seen.append(text)
                    return text.replace("uses", "使用").replace("and", "和")

                with patch.object(providers, "translate", side_effect=fake_mt):
                    res2 = selection.translate(ws, {"text": "Transformer uses flow matching"})
                self.assertNotIn("Transformer", seen[0])
                self.assertNotIn("flow matching", seen[0])
                self.assertEqual(res2["translation"], "Transformer 使用 流匹配")

    def test_selection_translate_injects_matched_rules_into_llm_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            ws = Workspace(home / "paper1")
            ws.root.mkdir(parents=True)
            write_json_atomic(ws.paper_path, {"blocks": []})
            seen_prompts = []

            def fake_cached(prompt, *_args):
                seen_prompts.append(prompt)
                return "使用 Transformer 进行训练。"

            with patch.object(config, "HOME", home), \
                 patch.object(config, "load", return_value={"selection_translation": {"provider": "llm"}}), \
                 patch.object(selection, "_translate_cached", side_effect=fake_cached):
                rules.save({"enabled": True, "rules": [{"source": "Transformer", "target": "Transformer"}]})
                res = selection.translate(ws, {"text": "We train a transformer model."})
            self.assertEqual(res["translation"], "使用 Transformer 进行训练。")
            self.assertIn("Transformer -> Transformer", seen_prompts[0])

    def test_plural_forms_and_distinct_placeholders(self):
        cfg = {
            "enabled": True,
            "rules": [
                {"source": "Transformer", "target": "111", "case_sensitive": False, "enabled": True},
                {"source": "policy", "target": "策略", "case_sensitive": False, "enabled": True},
                {"source": "loss", "target": "损失", "case_sensitive": False, "enabled": True},
            ],
        }
        self.assertEqual(rules.exact_match("Transformers", cfg), "111")
        self.assertEqual(rules.exact_match("policies", cfg), "策略")
        text = "Distinct from Transformers, state-of-the-art Transformers optimize policies and losses."
        protected, tokens = rules.protect(text, cfg)
        self.assertNotIn("Transformer", protected)
        self.assertNotIn("policies", protected)
        self.assertNotIn("losses", protected)
        self.assertEqual(len(tokens), 4)
        # All placeholders must be distinct and share no common 2-char prefix (safe for local NLLB no_repeat_ngram_size=3).
        prefixes = {tok[:2] for tok, _ in tokens}
        self.assertEqual(len(prefixes), 4)
        restored = rules.restore(protected, tokens)
        self.assertEqual(restored, "Distinct from 111, state-of-the-art 111 optimize 策略 and 损失.")
