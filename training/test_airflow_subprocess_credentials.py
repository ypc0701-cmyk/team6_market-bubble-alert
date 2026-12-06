"""Regression tests for Lane 2 Airflow 3 subprocess authentication."""

import ast
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]

DUMMY_KEY = {
    "type": "service_account",
    "project_id": "market-bubble-alert",
    "client_email": "dummy@example.invalid",
    "private_key": "DUMMY_PRIVATE_KEY_NOT_REAL",
}


def load_credential_helper():
    path = ROOT / "training" / "airflow_credentials.py"
    spec = importlib.util.spec_from_file_location(
        "lane2_auth_under_test",
        path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_airflow_connection():
    connection = Mock()
    connection.extra_dejson = {
        "keyfile_dict": DUMMY_KEY,
    }

    connection_class = Mock()
    connection_class.get.return_value = connection

    airflow = types.ModuleType("airflow")
    airflow.sdk = types.ModuleType("airflow.sdk")
    airflow.sdk.Connection = connection_class

    return airflow, airflow.sdk, connection_class


def load_weekly_task():
    """Extract the actual task function without importing Airflow DAGs."""
    path = ROOT / "dags" / "lane2_phase2_weekly.py"
    source = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(source)

    functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "run_weekly_pipeline"
    ]

    assert len(functions) == 1

    task = functions[0]
    task.decorator_list = []

    module = ast.fix_missing_locations(
        ast.Module(body=[task], type_ignores=[])
    )

    namespace = {}
    exec(compile(module, str(path), "exec"), namespace)

    return namespace["run_weekly_pipeline"]


class CredentialTests(unittest.TestCase):

    def test_environment_credentials_bypass_airflow(self):
        helper = load_credential_helper()
        airflow, sdk, connection_class = fake_airflow_connection()

        env = {
            "LANE2_GCP_KEY_JSON": json.dumps(DUMMY_KEY),
        }

        with patch.dict(sys.modules, {
            "airflow": airflow,
            "airflow.sdk": sdk,
        }):
            with patch.dict(os.environ, env, clear=True):
                with helper.airflow_credentials(target="prod"):
                    keyfile = Path(
                        os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
                    )
                    profile = Path(
                        os.environ["LANE2_DBT_PROFILES_DIR"]
                    ) / "profiles.yml"

                    self.assertTrue(keyfile.exists())
                    self.assertTrue(profile.exists())
                    self.assertNotIn(
                        "LANE2_GCP_KEY_JSON",
                        os.environ,
                    )

                    stored_key = json.loads(
                        keyfile.read_text(encoding="utf-8")
                    )

                    self.assertEqual(stored_key, DUMMY_KEY)
                    self.assertEqual(
                        os.environ["LANE2_DBT_TARGET"],
                        "prod",
                    )

                self.assertFalse(keyfile.exists())
                self.assertFalse(profile.exists())
                self.assertEqual(
                    os.environ["LANE2_GCP_KEY_JSON"],
                    json.dumps(DUMMY_KEY),
                )

            connection_class.get.assert_not_called()

    def test_airflow_fallback(self):
        helper = load_credential_helper()
        airflow, sdk, connection_class = fake_airflow_connection()

        with patch.dict(sys.modules, {
            "airflow": airflow,
            "airflow.sdk": sdk,
        }):
            with patch.dict(os.environ, {}, clear=True):
                with helper.airflow_credentials(target="dev"):
                    self.assertEqual(
                        os.environ["LANE2_DBT_TARGET"],
                        "dev",
                    )

        connection_class.get.assert_called_once_with(
            "google_cloud_default"
        )

    def test_invalid_service_account_rejected(self):
        helper = load_credential_helper()

        with patch.dict(
            os.environ,
            {"LANE2_GCP_KEY_JSON": '{"type":"user"}'},
            clear=True,
        ):
            with self.assertRaises(ValueError):
                with helper.airflow_credentials():
                    pass

    def test_weekly_dag_passes_credentials_safely(self):
        task = load_weekly_task()
        airflow, sdk, connection_class = fake_airflow_connection()

        output = io.StringIO()

        with patch.dict(sys.modules, {
            "airflow": airflow,
            "airflow.sdk": sdk,
        }):
            with patch(
                "subprocess.run"
            ) as run_mock:
                with contextlib.redirect_stdout(output):
                    task()

        run_mock.assert_called_once()

        args = run_mock.call_args.args
        kwargs = run_mock.call_args.kwargs

        command = args[0]
        env = kwargs["env"]

        self.assertIn("--airflow", command)
        self.assertIn("--prod-scoring", command)

        self.assertEqual(
            json.loads(env["LANE2_GCP_KEY_JSON"]),
            DUMMY_KEY,
        )

        self.assertNotIn(
            "LANE2_GCP_KEY_JSON",
            " ".join(command),
        )

        self.assertNotIn(
            DUMMY_KEY["private_key"],
            " ".join(command),
        )

        self.assertNotIn(
            DUMMY_KEY["private_key"],
            output.getvalue(),
        )

        connection_class.get.assert_called_once_with(
            "google_cloud_default"
        )

    def test_weekly_dag_rejects_invalid_credentials(self):
        task = load_weekly_task()
        airflow, sdk, connection_class = fake_airflow_connection()

        connection_class.get.return_value.extra_dejson = {
            "keyfile_dict": {"type": "user"},
        }

        with patch.dict(sys.modules, {
            "airflow": airflow,
            "airflow.sdk": sdk,
        }):
            with patch("subprocess.run") as run_mock:
                with self.assertRaises(ValueError):
                    task()

        run_mock.assert_not_called()





class Phase3CredentialTests(unittest.TestCase):

    def test_phase3_uses_airflow_credentials_and_cleans_up(self):
        helper = load_credential_helper()

        with patch.dict(
            os.environ,
            {"LANE2_GCP_KEY_JSON": json.dumps(DUMMY_KEY)},
        ):
            with helper.phase3_credentials():
                keyfile = os.environ.get(
                    "GOOGLE_APPLICATION_CREDENTIALS"
                )
                self.assertTrue(keyfile)
                self.assertTrue(Path(keyfile).is_file())
                self.assertNotIn("LANE2_GCP_KEY_JSON", os.environ)

            self.assertFalse(Path(keyfile).exists())
            self.assertIn("LANE2_GCP_KEY_JSON", os.environ)

    def test_phase3_preserves_local_adc(self):
        helper = load_credential_helper()

        with patch.dict(
            os.environ,
            {"LANE2_GCP_KEY_JSON": ""},
        ):
            before = os.environ.get(
                "GOOGLE_APPLICATION_CREDENTIALS"
            )

            with helper.phase3_credentials():
                self.assertEqual(
                    os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"),
                    before,
                )


if __name__ == "__main__":
    unittest.main()
