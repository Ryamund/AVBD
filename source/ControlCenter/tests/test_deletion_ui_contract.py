"""Compile only reviewed UI sources and exercise hidden controls and Mock replies."""
from contextlib import ExitStack
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from quality_gate import run_job
from release_trace import dotnet_environment

sys.path.insert(0, str(ROOT / "ControlCenter/runtime"))
from deletion_batch import batch_preview, batch_run
from film_deletion import Manager, read, store

SOURCES = (
    "ControlClient.cs", "FilmDeletionWindow.cs", "FilmConfirmation.cs",
    "FilmBatchConfirmation.cs", "ProcessingWindow.cs",
    "CancellationRefreshState.cs", "TaskCancellationClient.cs",
    "tests/RecoverySelectionTest.csproj", "tests/RecoverySelectionTest.cs",
    "tests/BatchUiTest.cs", "tests/FilmIdentityUiTest.cs",
)


class DeletionUiContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ExitStack() as stack:
            cls.work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="avbd-ui-")))
            cls.env = dotnet_environment(cls.work)
            for name in SOURCES:
                destination = cls.work / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / "ControlCenter" / name, destination)

            nuget = cls.work / "NuGet.Config"
            nuget.write_text('<configuration><packageSources><clear/></packageSources>'
                             '<fallbackPackageFolders><clear/></fallbackPackageFolders></configuration>', encoding="utf-8")
            feed = cls.work / "offline"
            feed.mkdir()
            project = cls.work / "tests/RecoverySelectionTest.csproj"
            flags = ["--disable-build-servers", "-m:1", "-p:ImportDirectoryBuildProps=false",
                     "-p:ImportDirectoryBuildTargets=false", "-p:ImportDirectoryPackagesProps=false",
                     "-p:UseSharedCompilation=false"]
            cls.run_dotnet("restore", ["restore", project, "--configfile", nuget, "--source", feed,
                                       "-p:NuGetAudit=false", *flags], timeout=60)
            cls.run_dotnet("build", ["build", project, "-c", "Release", "--no-restore",
                                     "-o", cls.work / "bin", *flags], timeout=90)
            cls.assembly = cls.work / "bin/RecoverySelectionTest.dll"
            cls.addClassCleanup(stack.pop_all().close)

    @classmethod
    def run_dotnet(cls, name, arguments, timeout=20):
        stdout = cls.work / (name + ".stdout")
        stderr = cls.work / (name + ".stderr")
        code, state, reason = run_job(["dotnet.exe", *map(str, arguments)], cls.work, cls.env, timeout, stdout, stderr)
        out, err = stdout.read_bytes(), stderr.read_bytes()
        print(f"{name} exitCode={code} jobState={state} {reason}", flush=True)
        sys.stdout.buffer.write(out)
        sys.stdout.buffer.flush()
        sys.stderr.buffer.write(err)
        sys.stderr.buffer.flush()
        if code != 0 or state:
            raise AssertionError(f"{name} exitCode={code} jobState={state} {reason}")
        return out

    def scenario(self, name):
        folder = self.work / name
        folder.mkdir()
        output = self.run_dotnet(name, [self.assembly, name, folder])
        self.assertIn(f"PASS {name}".encode(), output)

    def test_layout_buttons_and_batch_controls_fit_sizes_and_scaling(self):
        self.scenario("layout")

    def test_long_errors_paths_and_counts_do_not_displace_actions(self):
        self.scenario("layout_stress")

    def test_filtered_select_all_targets_only_visible_rows(self):
        self.scenario("filtered")

    def test_processing_refresh_keeps_sorted_anchor_and_selection(self):
        self.scenario("processing")

    def test_confirmed_films_multi_select(self):
        self.scenario("films")

    def test_pending_checkbox_selection(self):
        self.scenario("pending_checks")

    def test_pending_native_row_selection(self):
        self.scenario("pending_native")

    def test_partial_recovery_keeps_failed_selection_without_reauthorization(self):
        self.scenario("resume_partial")

    def test_failed_refresh_does_not_hide_the_batch_result(self):
        self.scenario("resume_refresh_failure")

    def test_new_delete_confirmation_once(self):
        self.scenario("delete_confirm")

    def test_partial_delete_refreshes_and_displays_each_outcome(self):
        self.scenario("delete_partial")

    def test_resource_details_for_single_batch_and_resume(self):
        self.scenario("resource_details")

    def test_single_middle_row_delete_preserves_scroll(self):
        self.scenario("delete_one_scroll")

    def test_consecutive_deletions_follow_the_visible_neighbor(self):
        self.scenario("delete_consecutive_scroll")

    def test_refresh_keeps_unprocessed_checked_ids(self):
        self.scenario("refresh_checks")

    def test_local_poster_association_and_black_placeholder(self):
        self.scenario("posters")

    def test_anomaly_tab_is_not_a_bulk_delete_surface(self):
        self.scenario("issues")

    def test_processing_filter_and_batch_classification_scope(self):
        self.scenario("processing_scope")


class DeletionStateFixtures(unittest.TestCase):
    def test_backend_batch_persists_authorization_and_isolates_failure(self):
        with tempfile.TemporaryDirectory(prefix="avbd-partial-") as folder:
            tx = Path(folder)
            keys = ("fails-first", "succeeds")
            plans = {key: dict(key=key, hosts=[], issues=[]) for key in keys}
            manager = SimpleNamespace(tx=tx, c=SimpleNamespace(cfg={}), s=Mock(),
                                      plan=Mock(side_effect=plans.__getitem__))
            batch = batch_preview(manager, keys, "delete")
            ids = batch["children"]
            attempts = []

            def run(transaction):
                path = tx / (transaction + ".json")
                state = read(path, {})
                self.assertTrue(state["confirmed"])
                attempts.append(state["plan"]["key"])
                if transaction == ids[0] and len(attempts) == 1:
                    raise OSError("isolated blocked item")
                state["phase"] = "COMPLETED"
                store(path, state)

            with patch("film_deletion.Manager") as worker:
                worker.return_value.run.side_effect = run
                result = batch_run(manager, batch["id"], confirm=True)
                self.assertEqual(result["phase"], "PARTIAL_FAILURE")
                self.assertEqual(attempts, list(keys))
                self.assertEqual(read(tx / (ids[0] + ".json"), {})["error"], "isolated blocked item")
                self.assertEqual(read(tx / (ids[1] + ".json"), {})["phase"], "COMPLETED")
                plan_count = manager.plan.call_count
                self.assertEqual(batch_run(manager, batch["id"])["phase"], "COMPLETED")
                self.assertEqual(attempts, [*keys, keys[0]])
                self.assertEqual(manager.plan.call_count, plan_count)
            self.assertEqual(manager.s.mock_calls, [])

    def test_non_films_rejected_before_catalog_touches_databases(self):
        with tempfile.TemporaryDirectory(prefix="avbd-anomaly-") as folder:
            state = Path(folder)
            keys = [f"{letter * 40}-1" for letter in "abc"]
            rows = {
                keys[0]: dict(source=str(state / "附件"), stage="excluded", userDecision="extra"),
                keys[1]: dict(source=str(state / "归属待定"), stage="review", userDecision="review"),
                keys[2]: dict(source=str(state / "behind-the-scenes.mp4"), stage="done", key=keys[2],
                              hash="c" * 40, target=str(state / "publish" / keys[2] / "behind-the-scenes.mp4")),
            }
            store(state / "download-intake.json", rows)
            store(state / "download-intake-config.json", {"publishRoot": str(state / "publish")})
            cfg = dict(state=str(state), amaneData=str(state / "amane"), embyData=str(state / "emby"),
                       thunderRoot=str(state / "thunder"))
            service = Mock()
            with patch("deletion_catalog.db", side_effect=AssertionError("Unexpected database access")) as database:
                result = Manager(cfg, service).listing()
                database.assert_not_called()
            self.assertEqual(result["films"], [])
            self.assertEqual({item["key"] for item in result["issues"]}, set(keys))
            self.assertEqual(service.mock_calls, [])
            self.assertFalse(any(state.rglob("*.mp4")))

