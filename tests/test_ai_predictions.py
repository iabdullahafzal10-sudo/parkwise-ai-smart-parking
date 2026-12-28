"""Phase 5 Step 2 tests for AI prediction reliability (no live DB or model edits)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

from modules import ai_predictions
from modules.ai_predictions import (
    DAY_OF_WEEK_OPTIONS,
    MODEL_PATH,
    AIPredictionError,
    ModelLoadError,
    _load_cached_model,
    load_prediction_model,
    predict_occupancy,
    resolve_day_of_week,
    resolve_model_path,
)


def _render_ai_predictions_page(user):
    import sys
    from pathlib import Path

    repo_root = str(Path(r"D:\5th_Semester\AI\Lab\Project\ParkWise"))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    from modules.ai_predictions import show_ai_predictions

    show_ai_predictions(user)


class AIPredictionReliabilityTests(unittest.TestCase):

    def setUp(self):
        _load_cached_model.clear()
        self.driver = {"id": 1, "full_name": "Driver", "role": "driver"}

    def tearDown(self):
        _load_cached_model.clear()

    def test_model_path_resolves_exact_case_relative_to_project_root(self):
        expected = Path(ai_predictions.__file__).resolve().parents[1] / "models" / "parkwise_model.pkl"
        self.assertEqual(MODEL_PATH, expected)
        self.assertEqual(MODEL_PATH.name, "parkwise_model.pkl")
        self.assertTrue(MODEL_PATH.is_file())

        # Path resolution must not depend on the current working directory.
        previous_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp_dir:
            try:
                os.chdir(tmp_dir)
                self.assertEqual(resolve_model_path(), expected)
            finally:
                os.chdir(previous_cwd)

    def test_model_loading_uses_cache_resource(self):
        fake_model = MagicMock()
        fake_model.predict.return_value = [272.11]

        with tempfile.TemporaryDirectory() as tmp_dir:
            dummy_file = Path(tmp_dir) / "parkwise_model.pkl"
            dummy_file.write_bytes(b"placeholder")

            with patch("modules.ai_predictions.joblib.load", return_value=fake_model) as mock_load:
                first = load_prediction_model(dummy_file)
                second = load_prediction_model(dummy_file)

            self.assertIs(first, fake_model)
            self.assertIs(second, fake_model)
            mock_load.assert_called_once_with(str(dummy_file.resolve()))

    def test_missing_model_file_raises_safe_error_and_renders_ui_message(self):
        missing_path = Path(tempfile.gettempdir()) / "nonexistent_parkwise_model_12345.pkl"
        with self.assertRaisesRegex(ModelLoadError, "not found"):
            load_prediction_model(missing_path)

        with patch.object(ai_predictions, "MODEL_PATH", missing_path):
            at = AppTest.from_function(_render_ai_predictions_page, args=(self.driver,)).run(timeout=10)

        self.assertFalse(at.exception)
        self.assertEqual(len(at.error), 1)
        self.assertIn("not found", at.error[0].value.lower())

    def test_model_loading_exception_raises_safe_error_and_renders_ui_message(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            corrupt_file = Path(tmp_dir) / "parkwise_model.pkl"
            corrupt_file.write_bytes(b"corrupt")

            with patch("modules.ai_predictions.joblib.load", side_effect=OSError("corrupt pickle")):
                with self.assertRaisesRegex(ModelLoadError, "Unable to load"):
                    load_prediction_model(corrupt_file)

            with patch.object(ai_predictions, "MODEL_PATH", corrupt_file), \
                 patch("modules.ai_predictions.joblib.load", side_effect=OSError("corrupt pickle")):
                at = AppTest.from_function(_render_ai_predictions_page, args=(self.driver,)).run(timeout=10)

        self.assertFalse(at.exception)
        self.assertEqual(len(at.error), 1)
        self.assertIn("Unable to load", at.error[0].value)

    def test_valid_prediction_with_real_model_and_feature_compatibility(self):
        model = load_prediction_model()
        result = predict_occupancy(
            model=model,
            location="BHMBCCMST01",
            capacity=500,
            occupancy=250,
            previous=245,
            time_difference=10,
            hour=10,
            day="Tuesday",
            month=12,
        )
        self.assertAlmostEqual(result["raw_prediction"], 272.1059563492063, places=6)
        self.assertAlmostEqual(result["predicted_occupancy"], 272.1059563492063, places=6)
        self.assertFalse(result["was_clamped"])
        self.assertEqual(result["available_spaces"], 500 - 272)
        self.assertEqual(int(result["features"].iloc[0]["DayOfWeek"]), 1)
        self.assertEqual(int(result["features"].iloc[0]["IsWeekend"]), 0)

    def test_invalid_inputs_are_rejected(self):
        fake_model = MagicMock()
        valid = dict(
            model=fake_model,
            location="BHMBCCMKT01",
            capacity=100,
            occupancy=50,
            previous=45,
            time_difference=10,
            hour=10,
            day="Monday",
            month=6,
        )

        invalid_cases = [
            {"location": "   "},
            {"location": None},
            {"capacity": 0},
            {"capacity": float("nan")},
            {"capacity": True},
            {"occupancy": -1},
            {"occupancy": 101},
            {"previous": -1},
            {"previous": 101},
            {"time_difference": 0},
            {"time_difference": float("inf")},
            {"hour": 24},
            {"hour": -1},
            {"day": "Funday"},
            {"day": 7},
            {"month": 0},
            {"month": 13},
        ]

        for override in invalid_cases:
            params = {**valid, **override}
            with self.subTest(override=override):
                with self.assertRaises(AIPredictionError):
                    predict_occupancy(**params)
        fake_model.predict.assert_not_called()

    def test_prediction_exception_is_handled_safely_in_service_and_ui(self):
        failing_model = MagicMock()
        failing_model.predict.side_effect = RuntimeError("internal sklearn error")

        with self.assertRaisesRegex(AIPredictionError, "Unable to generate"):
            predict_occupancy(failing_model, "BHMBCCMKT01", 100, 50, 45, 10, 10, "Monday", 6)

        with patch("modules.ai_predictions.joblib.load", return_value=failing_model):
            at = AppTest.from_function(_render_ai_predictions_page, args=(self.driver,)).run(timeout=10)
            at.form_submit_button[0].click().run(timeout=10)

        self.assertFalse(at.exception)
        self.assertEqual(len(at.error), 1)
        self.assertIn("Unable to generate", at.error[0].value)

    def test_nan_and_infinite_prediction_outputs_are_rejected(self):
        for bad_output in (float("nan"), float("inf"), float("-inf")):
            bad_model = MagicMock()
            bad_model.predict.return_value = [bad_output]
            with self.subTest(bad_output=bad_output):
                with self.assertRaisesRegex(AIPredictionError, "non-finite"):
                    predict_occupancy(bad_model, "BHMBCCMKT01", 100, 50, 45, 10, 10, "Monday", 6)

    def test_prediction_below_zero_is_clamped_while_preserving_raw_output(self):
        neg_model = MagicMock()
        neg_model.predict.return_value = [-12.7]
        result = predict_occupancy(neg_model, "BHMBCCMKT01", 100, 5, 10, 10, 10, "Monday", 6)

        self.assertEqual(result["raw_prediction"], -12.7)
        self.assertEqual(result["predicted_occupancy"], 0.0)
        self.assertTrue(result["was_clamped"])
        self.assertEqual(result["available_spaces"], 100)

    def test_prediction_above_capacity_is_clamped_while_preserving_raw_output(self):
        high_model = MagicMock()
        high_model.predict.return_value = [145.6]
        result = predict_occupancy(high_model, "BHMBCCMKT01", 100, 95, 90, 10, 10, "Monday", 6)

        self.assertEqual(result["raw_prediction"], 145.6)
        self.assertEqual(result["predicted_occupancy"], 100.0)
        self.assertTrue(result["was_clamped"])
        self.assertEqual(result["available_spaces"], 0)

    def test_monday_to_sunday_mapping_and_ui_selectbox(self):
        expected_days = [
            ("Monday", 0, 0),
            ("Tuesday", 1, 0),
            ("Wednesday", 2, 0),
            ("Thursday", 3, 0),
            ("Friday", 4, 0),
            ("Saturday", 5, 1),
            ("Sunday", 6, 1),
        ]
        self.assertEqual(list(DAY_OF_WEEK_OPTIONS.keys()), [d[0] for d in expected_days])

        mock_model = MagicMock()
        mock_model.predict.return_value = [50.0]

        for name, expected_idx, expected_weekend in expected_days:
            self.assertEqual(resolve_day_of_week(name), expected_idx)
            self.assertEqual(resolve_day_of_week(expected_idx), expected_idx)
            result = predict_occupancy(mock_model, "BHMBCCMKT01", 100, 50, 45, 10, 10, name, 6)
            row = result["features"].iloc[0]
            self.assertEqual(int(row["DayOfWeek"]), expected_idx)
            self.assertEqual(int(row["IsWeekend"]), expected_weekend)

        with patch("modules.ai_predictions.joblib.load", return_value=mock_model):
            at = AppTest.from_function(_render_ai_predictions_page, args=(self.driver,)).run(timeout=10)
            self.assertEqual(at.selectbox[0].options, [d[0] for d in expected_days])
            at.selectbox[0].select("Sunday")
            at.form_submit_button[0].click().run(timeout=10)

        self.assertFalse(at.exception)
        self.assertFalse(at.error)
        self.assertEqual(at.metric[1].value, "50 Vehicles")
        passed_df = mock_model.predict.call_args[0][0]
        self.assertEqual(int(passed_df.iloc[0]["DayOfWeek"]), 6)
        self.assertEqual(int(passed_df.iloc[0]["IsWeekend"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
