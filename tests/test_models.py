from __future__ import annotations

import unittest

from chatmock.model_registry import (
    UnsupportedModelError,
    allowed_efforts_for_model,
    list_public_models,
    normalize_model_name,
)


class ModelRegistryTests(unittest.TestCase):
    def test_normalizes_aliases(self) -> None:
        self.assertEqual(normalize_model_name("gpt6-luna"), "gpt-6-luna")
        self.assertEqual(normalize_model_name("gpt6.1-terra"), "gpt-6.1-terra")
        self.assertEqual(normalize_model_name("gpt6.2-sol"), "gpt-6.2-sol")
        self.assertEqual(normalize_model_name("gpt-6-luna-latest"), "gpt-6-luna")
        self.assertEqual(normalize_model_name(None), "gpt-6-luna")

    def test_strips_reasoning_suffixes(self) -> None:
        self.assertEqual(normalize_model_name("gpt-6-luna-high"), "gpt-6-luna")
        for model in ("gpt-5.5", "gpt5.4", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-6-astra"):
            with self.subTest(model=model), self.assertRaises(UnsupportedModelError):
                normalize_model_name(model)

    def test_allowed_efforts_follow_registry(self) -> None:
        efforts = frozenset(("none", "low", "medium", "high", "xhigh", "max"))
        for model in ("gpt-6-luna", "gpt-6.1-terra"):
            with self.subTest(model=model):
                self.assertEqual(allowed_efforts_for_model(model), efforts)
        self.assertEqual(allowed_efforts_for_model("gpt-6.2-sol"), efforts - {"none"})

    def test_public_models_include_variants(self) -> None:
        models = ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol")
        efforts = ("max", "xhigh", "high", "medium", "low", "none")
        expected = [
            *models,
            *(f"{model}-{effort}" for model in models[:2] for effort in efforts),
            *(f"gpt-6.2-sol-{effort}" for effort in efforts if effort != "none"),
        ]
        self.assertCountEqual(list_public_models(expose_reasoning_models=True), expected)


if __name__ == "__main__":
    unittest.main()
