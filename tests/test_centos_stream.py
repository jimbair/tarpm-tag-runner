#!/usr/bin/env python3
"""CentOS Stream backend coverage: anonymous Koji resolution and config files."""
import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_tarpm_tag_runner import RunnerTestCase, mod


class CentOSStreamTests(RunnerTestCase):
    """CentOS Stream tags resolve to the anonymous stream Koji instance."""

    def setUp(self):
        super().setUp()
        # main() reassigns SIZE_HUB for every invocation; restore it after each
        # test so direct-call tests and other suites see the default hub.
        self.default_size_hub = mod.SIZE_HUB
        self.addCleanup(lambda: setattr(mod, "SIZE_HUB", self.default_size_hub))

    def list_output(self, *options):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = mod.main(self.argv + ["--list"] + list(options))
        return result, stdout.getvalue(), stderr.getvalue()

    def seed_stream_tag(self, text, tag="c10s"):
        (self.downloads / f"tag-{tag}.txt").write_text(
            mod.RPM_TAG_CACHE_HEADER + text, encoding="utf-8")

    def test_stream_tag_detection(self):
        for tag in ("c9s", "c10s", "c11s", "c10s-pending", "c9s_build"):
            with self.subTest(tag=tag):
                config = mod.stream_tag_config(tag)
                self.assertIsNotNone(config)
                self.assertEqual(config["server"], mod.STREAM_HUB)
                self.assertEqual(config["topurl"], mod.STREAM_TOPURL)
        for tag in ("", None, "f44", "fedora", "c9", "C10S", "c10sx", "c10s.1", "c10s-x y"):
            with self.subTest(tag=tag):
                self.assertIsNone(mod.stream_tag_config(tag))

    def test_configure_sets_hub_for_stream_and_resets_fedora(self):
        args = mod.parse_args(["-t", "c10s"])
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            mod.configure_tag_backend(args)
        self.assertEqual(mod.SIZE_HUB, mod.STREAM_HUB)

        # A leaked stream value must be reset for non-stream tags on every run.
        mod.SIZE_HUB = mod.STREAM_HUB
        args = mod.parse_args(["-t", "f44"])
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            mod.configure_tag_backend(args)
        self.assertEqual(mod.SIZE_HUB, mod.DEFAULT_SIZE_HUB)

    def test_list_query_uses_stream_config_and_hub(self):
        self.argv = ["-t", "c10s", "-d", str(self.downloads), "--no-run-log"]
        output = "a-1-1 c10s user\nb-2-1 c10s user\n"
        with patch.object(mod, "run", return_value=(0, output)) as command:
            result, stdout, stderr = self.list_output()
        self.assertEqual(result, 0)
        cmd = command.call_args.args[0]
        # -c names the hidden profile file and -p selects its dedicated section.
        self.assertEqual(cmd[:2], ["koji", "-c"])
        self.assertEqual(cmd[3:5], ["-p", mod.STREAM_PROFILE])
        cfg = Path(cmd[2])
        self.assertTrue(cfg.is_file())
        self.assertEqual(cfg.name, ".koji-stream.conf")
        self.assertEqual(cfg.parent, Path(self.downloads).resolve())
        text = cfg.read_text()
        for line in (f"[{mod.STREAM_PROFILE}]", f"server = {mod.STREAM_HUB}",
                     f"topurl = {mod.STREAM_TOPURL}", "authtype = noauth",
                     "serverca =", "cert ="):
            self.assertIn(line, text.splitlines())
        # A [koji] section would merge with the site's /etc/koji.conf settings.
        self.assertNotIn("[koji]", text)
        self.assertEqual(cmd[5:], ["latest-pkg", "--all", "--type=rpm", "c10s"])
        # Listing stays clean and the snapshot is published with the plain header.
        self.assertEqual(stdout, "a-1-1\nb-2-1\n")
        self.assertIn("using CentOS Stream Koji hub for tag c10s", stderr)
        self.assertEqual((self.downloads / "tag-c10s.txt").read_text(),
                         mod.RPM_TAG_CACHE_HEADER + output)

    def test_cached_stream_list_needs_no_koji_and_creates_no_config(self):
        self.argv = ["-t", "c10s", "-d", str(self.downloads), "--no-run-log"]
        self.seed_stream_tag("a-1-1\n")
        with patch.object(mod, "run",
                          side_effect=AssertionError("koji must not run for cached listing")) as command:
            result, stdout, stderr = self.list_output()
        self.assertEqual(result, 0)
        self.assertEqual(stdout, "a-1-1\n")
        command.assert_not_called()
        self.assertFalse((self.downloads / ".koji-stream.conf").exists())

    def test_fetch_command_uses_stream_config(self):
        args = mod.parse_args(["-t", "c10s", "-d", str(self.downloads), "--no-run-log"])
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return 0, ""

        with patch.object(mod, "run", side_effect=fake_run):
            with contextlib.redirect_stdout(io.StringIO()):
                result = mod.fetch_one("demo-1-1", args, None,
                                       download_dir=self.root / "fetch")
        self.assertTrue(result.ok)
        cmd = captured["cmd"]
        self.assertEqual(cmd[:2], ["koji", "-c"])
        self.assertEqual(cmd[3:5], ["-p", mod.STREAM_PROFILE])
        cfg = Path(cmd[2])
        self.assertTrue(cfg.is_file())
        self.assertEqual(cfg.name, ".koji-stream.conf")
        text = cfg.read_text()
        self.assertIn(f"server = {mod.STREAM_HUB}", text)
        self.assertIn(f"topurl = {mod.STREAM_TOPURL}", text)
        self.assertEqual(cmd[5:], ["download-build", "demo-1-1"])

    def test_backend_choice_is_logged_after_setup_validation(self):
        runlog = self.root / "run.log"
        self.seed_stream_tag("a-1-1\n")
        log_patch = patch.object(mod, "RUNLOG", mod.RunLog())
        fresh = log_patch.start()
        self.addCleanup(log_patch.stop)
        self.addCleanup(lambda: fresh._fh.close() if fresh._fh else None)
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            result = mod.main(["-t", "c10s", "-d", str(self.downloads),
                               "--run-log", str(runlog), "--list"])
        self.assertEqual(result, 0)
        lines = runlog.read_text().splitlines()
        self.assertIn(" start ", lines[0])
        self.assertTrue(any("using CentOS Stream Koji hub for tag c10s" in line
                            for line in lines[1:]))

        # Invocations rejected during validation do not announce a backend.
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            result = mod.main(["-t", "c10s", "-d", str(self.downloads), "--list",
                               "--run-log", str(self.downloads / "run.json")])
        self.assertEqual(result, 2)
        self.assertNotIn("using CentOS Stream Koji hub", stderr.getvalue())

    def test_fedora_commands_have_no_profile_options(self):
        args = mod.parse_args(["-t", "f44", "-d", str(self.downloads)])
        self.assertEqual(mod.koji_cmd(args), ["koji"])
        self.assertFalse((self.downloads / ".koji-stream.conf").exists())

    def test_profile_failure_is_setup_error_before_manifest(self):
        self.argv = ["-t", "c10s", "-d", str(self.downloads),
                     "-r", str(self.root / "report.txt"), "--no-run-log"]
        self.seed_stream_tag("demo-1-1\n")
        manifest = self.downloads / "run.json"
        self.write_manifest(manifest, ["old-1-1"], "previous")
        before = manifest.read_bytes()
        # A directory where the profile belongs makes the atomic replace fail.
        (self.downloads / ".koji-stream.conf").mkdir()
        with patch.object(mod, "process_build",
                          side_effect=AssertionError("no build may start")) as build:
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                result = mod.main(self.argv)
        self.assertEqual(result, 2)
        build.assert_not_called()
        self.assertIn("cannot save CentOS Stream Koji config", stderr.getvalue())
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse((self.downloads / "journal.jsonl").exists())
        self.assertFalse((self.root / "report.txt").exists())

    def test_ensure_stream_config_memoizes_per_invocation(self):
        args = mod.parse_args(["-t", "c10s", "-d", str(self.downloads)])
        first = mod.ensure_stream_config(args)
        with patch.object(mod.os, "replace", side_effect=AssertionError("must not rewrite the profile")):
            second = mod.ensure_stream_config(args)
        self.assertEqual(first, second)

    def test_ensure_stream_config_resolves_relative_dir(self):
        cwd = Path.cwd()
        os.chdir(self.root)  # temp dir; config lands under it as "rpms/"
        self.addCleanup(os.chdir, cwd)
        args = mod.parse_args(["-t", "c10s", "-d", "rpms"])
        cfg = mod.ensure_stream_config(args)
        self.assertTrue(cfg.is_absolute())  # fetch runs with cwd=download dir
        self.assertEqual(cfg, (self.root / "rpms" / ".koji-stream.conf").resolve())
        self.assertTrue(cfg.is_file())

    def test_ensure_stream_config_fails_cleanly(self):
        blocker = self.root / "blocked"  # a file where DIR should be a directory
        blocker.write_text("not a directory")
        args = mod.parse_args(["-t", "c10s", "-d", str(blocker)])
        with self.assertRaises(mod.UsageError) as ctx:
            mod.ensure_stream_config(args)
        self.assertIn("cannot save CentOS Stream Koji config", str(ctx.exception))

    def test_protected_report_path_matches_existing_file(self):
        cfg = self.downloads / ".koji-stream.conf"
        cfg.write_text("stale profile from a previous run")
        args = mod.parse_args(["-t", "c10s", "-d", str(self.downloads),
                               "--report", str(cfg)])
        with self.assertRaises(mod.UsageError) as ctx:
            mod.validate_output_paths(args)
        self.assertIn(".koji-stream.conf", str(ctx.exception))

    def test_size_hub_validation_for_stream_tag(self):
        path = self.downloads / mod.STREAM_SIZE_CACHE_NAME
        args = mod.parse_args(["-t", "c10s"])
        mod.SIZE_HUB = mod.STREAM_HUB  # main() sets this before size lookups
        payload = {"schema_version": mod.SIZE_CACHE_VERSION, "hub": mod.STREAM_HUB,
                   "exclude_debuginfo": True, "builds": {
                       "a-1-1": {"build_id": 7, "bytes_by_arch": {"x86_64": 100}}}}
        path.write_text(json.dumps(payload))
        with contextlib.redirect_stdout(io.StringIO()):
            builds = mod.read_size_cache(path, args)
        self.assertEqual(builds, payload["builds"])

        # A Fedora-hub snapshot is not reused for a stream tag.
        payload["hub"] = mod.DEFAULT_SIZE_HUB
        path.write_text(json.dumps(payload))
        with contextlib.redirect_stdout(io.StringIO()):
            builds = mod.read_size_cache(path, args)
        self.assertEqual(builds, {})

    def test_stream_config_file_is_protected_for_report_destinations(self):
        report = self.downloads / ".koji-stream.conf"
        args = mod.parse_args(["-t", "c10s", "-d", str(self.downloads),
                               "--report", str(report)])
        with self.assertRaises(mod.UsageError) as ctx:
            mod.validate_output_paths(args)
        self.assertIn(".koji-stream.conf", str(ctx.exception))

    def test_every_backend_state_file_is_protected_for_any_tag(self):
        # A Fedora report must not land where a later stream run would
        # overwrite it, and the reverse.
        for tag in ("f44", "c10s"):
            for name in (".koji-stream.conf", mod.SIZE_CACHE_NAME,
                         mod.STREAM_SIZE_CACHE_NAME):
                with self.subTest(tag=tag, name=name):
                    report = self.downloads / name
                    args = mod.parse_args(["-t", tag, "-d", str(self.downloads),
                                           "--report", str(report)])
                    with self.assertRaises(mod.UsageError) as ctx:
                        mod.validate_output_paths(args)
                    self.assertIn(name, str(ctx.exception))

    def test_stream_size_lookup_keeps_fedora_size_cache(self):
        self.argv = ["-t", "c10s", "-d", str(self.downloads), "--no-run-log"]
        self.seed_stream_tag("b-1-1\na-1-1\n")
        fedora = self.downloads / mod.SIZE_CACHE_NAME
        fedora.write_text(json.dumps({
            "schema_version": mod.SIZE_CACHE_VERSION, "hub": mod.DEFAULT_SIZE_HUB,
            "exclude_debuginfo": True, "builds": {
                "demo-1-1": {"build_id": 5, "bytes_by_arch": {"x86_64": 50}}}}))
        before = fedora.read_bytes()
        with patch.object(mod, "fetch_size_metadata", side_effect=[
                ({"a-1-1": 1, "b-1-1": 2}, {}),
                ({}, {1: {"x86_64": 200}, 2: {"x86_64": 1000}})]):
            result, stdout, stderr = self.list_output("--sort", "asc")
        self.assertEqual(result, 0)
        self.assertEqual(stdout, "a-1-1\nb-1-1\n")
        self.assertEqual(fedora.read_bytes(), before)
        stream = json.loads((self.downloads / mod.STREAM_SIZE_CACHE_NAME).read_text())
        self.assertEqual(stream["hub"], mod.STREAM_HUB)
        self.assertEqual(sorted(stream["builds"]), ["a-1-1", "b-1-1"])

    def test_cached_sizes_sort_end_to_end(self):
        self.argv = ["-t", "c10s", "-d", str(self.downloads), "--no-run-log"]
        self.seed_stream_tag("b-1-1\na-1-1\n")
        path = self.downloads / mod.STREAM_SIZE_CACHE_NAME
        payload = {"schema_version": mod.SIZE_CACHE_VERSION, "hub": mod.STREAM_HUB,
                   "exclude_debuginfo": True, "builds": {
                       "b-1-1": {"build_id": 2, "bytes_by_arch": {"x86_64": 1000}},
                       "a-1-1": {"build_id": 1, "bytes_by_arch": {"x86_64": 200}}}}
        path.write_text(json.dumps(payload))
        with patch.object(mod, "run",
                          side_effect=AssertionError("koji must not run for cached sizes")) as command:
            result, stdout, stderr = self.list_output("--sort", "asc")
        self.assertEqual(result, 0)
        command.assert_not_called()
        # Sorted by selected bytes ascending; the stream hub global was set in main.
        self.assertEqual(stdout, "a-1-1\nb-1-1\n")
        self.assertEqual(mod.SIZE_HUB, mod.STREAM_HUB)
