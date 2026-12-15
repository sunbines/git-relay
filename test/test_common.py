import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
from unittest.mock import patch

from support import ROOT, TempCase

import relay_common as common


class SafeReplacementTests(TempCase):
    def test_publish_restores_original_after_failed_rename(self):
        dest = self.root / "repository"
        dest.mkdir()
        (dest / "old.txt").write_text("keep")
        stage = common.prepare_stage(dest, safe_replace=True)
        (stage / "new.txt").write_text("replace")
        self.assertTrue((dest / "old.txt").exists())
        replace = os.replace

        def fail_stage(source, target):
            if source == stage:
                raise PermissionError("destination locked")
            replace(source, target)

        with patch.object(os, "replace", side_effect=fail_stage), self.assertRaises(PermissionError):
            common.publish_clone(stage, dest, safe_replace=True)
        self.assertEqual((dest / "old.txt").read_text(), "keep")
        self.assertEqual(list(self.root.glob(".repository.backup-*")), [])

        common.publish_clone(stage, dest, safe_replace=True)
        self.assertEqual((dest / "new.txt").read_text(), "replace")
        self.assertFalse((dest / "old.txt").exists())


class ConfigurationTests(TempCase):
    def test_defaults_with_no_file(self):
        remote, clone, git = common.load_config(self.root / "missing.toml")
        self.assertEqual((remote.port, remote.backend, remote.user, clone.jobs, git.remote),
                         (22, "auto", "root", 4, "origin"))
        self.assertIsNone(common.configured_sync_repo(git, self.root / "missing.toml"))

    def test_environment_precedence_and_relative_paths(self):
        config = self.root / "profiles" / "office.toml"
        config.parent.mkdir()
        config.write_text('[remote]\nhost="file.example"\nport=2200\n'
                          '[clone]\ncache=true\nresume=true\n'
                          '[git]\nrepo_dir="project"\nrepositories=["one", "two"]\n')
        with patch.dict(os.environ, {"GIT_RELAY_HOST": "env.example", "GIT_RELAY_DEPTH": "2"}):
            remote, clone, git = common.load_config(config)
        self.assertEqual((remote.host, remote.port, clone.depth), ("env.example", 2200, 2))
        self.assertTrue(clone.cache and clone.resume)
        self.assertEqual(git.repositories, ("one", "two"))
        self.assertEqual(common.configured_sync_repo(git, config), config.parent / "project")
        self.assertEqual(common.profile_path(self.root / "main.toml", "office"), config)

    def test_explicit_and_environment_users_override_default_root(self):
        path = self.root / "conf.toml"
        path.write_text('[remote]\nuser="builder"\n')
        self.assertEqual(common.load_config(path)[0].user, "builder")
        with patch.dict(os.environ, {"GIT_RELAY_USER": "operator"}):
            self.assertEqual(common.load_config(path)[0].user, "operator")

    def test_example_starts_with_remote_and_uses_root(self):
        sample = ROOT / "conf/git-relay.toml.example"
        self.assertTrue(sample.read_text(encoding="utf-8").startswith("[remote]\n"))
        self.assertEqual(common.load_config(sample)[0].user, "root")

    def test_invalid_config_and_profile(self):
        path = self.root / "conf.toml"
        for text in ('[clone]\ndepth=-1', '[git]\nmode="invalid"',
                     '[remote]\nport="odd"', '[git]\nrepositories=[42]',
                     '[remote]\ntraffic_budget_bytes=-1', '[clone]\nresume_max_bytes=0'):
            with self.subTest(text=text):
                path.write_text(text)
                with self.assertRaises(common.RelayError):
                    common.load_config(path)
        for name in ("../outside", "x/y", "-bad", "does-not-exist"):
            with self.subTest(name=name), self.assertRaises(common.RelayError):
                common.profile_path(path, name)

    def test_render_round_trip_omits_password(self):
        dest = self.root / "conf.toml"
        text = common.render_config(common.Remote(host="relay", user="git", password="private"),
                                    common.CloneOptions(resume=True),
                                    common.GitOptions(repositories=("folder with spaces",)))
        self.assertNotIn("private", text)
        dest.write_text(text, encoding="utf-8")
        remote, clone, git = common.load_config(dest)
        self.assertEqual((remote.host, remote.password, clone.resume, git.repositories),
                         ("relay", "", True, ("folder with spaces",)))

    def test_packaged_version_metadata_without_git(self):
        pretend_source = self.root / "relay_common.py"
        pretend_source.with_name(common.BUILD_METADATA_FILE).write_text(json.dumps({
            "commit": "abcdef", "committed_at": "2026-12-01", "subject": "Release",
            "built_at": "2026-12-02",
        }))
        with patch.object(common, "__file__", str(pretend_source)), \
             patch.object(common, "checkout_revision") as checkout:
            version = common.version_report()
        self.assertIn("Commit: abcdef", version)
        self.assertNotIn("Commit subject", version)
        self.assertIn(f"Repository: {common.REPO_URL}", version)
        self.assertIn("Built: 2026-12-02", version)
        checkout.assert_not_called()


class LocalRepositoryTests(TempCase):
    def test_archive_validation_and_extraction(self):
        path = self.root / "sample.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            good = tarfile.TarInfo("good.txt")
            good.size = len(b"contents")
            archive.addfile(good, io.BytesIO(b"contents"))
        stage = self.root / "stage"
        common.extract_archive(path, stage)
        self.assertEqual((stage / "good.txt").read_bytes(), b"contents")
        for name in ("../outside", r"folder\..\outside", "/absolute", "C:/absolute"):
            with self.subTest(name=name), self.assertRaises(common.RelayError):
                common.validate_member(tarfile.TarInfo(name))
        link = tarfile.TarInfo("subdir/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../outside"
        with self.assertRaises(common.RelayError):
            common.validate_member(link)
        link.linkname = "../inside"
        common.validate_member(link)

    def test_validation_precedes_all_extraction(self):
        path = self.root / "test.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            archive.addfile(tarfile.TarInfo("would-be-created"))
            archive.addfile(tarfile.TarInfo("../outside"))
        stage = self.root / "stage"
        with self.assertRaises(common.RelayError):
            common.extract_archive(path, stage)
        self.assertFalse(stage.exists())

    def test_stage_requires_force_for_populated_directory(self):
        dest = self.root / "repository"
        dest.mkdir()
        (dest / "untracked").write_text("preserve me")
        with self.assertRaises(common.RelayError):
            common.prepare_stage(dest)
        self.assertTrue((dest / "untracked").exists())
        stage = common.prepare_stage(dest, force=True)
        self.assertEqual(stage.parent, dest.parent)
        self.assertFalse(dest.exists())

    def test_force_rejects_parent_of_working_directory(self):
        repo = self.root / "repo"
        cwd = repo / "inner"
        cwd.mkdir(parents=True)
        with self.assertRaises(common.RelayError):
            common.prepare_stage(repo, force=True, working_dir=cwd)
        self.assertTrue(cwd.is_dir())

    def test_resolve_local_repository_through_download_directory(self):
        target = self.root / "unusual-project-1772"
        target.mkdir()
        options = common.CloneOptions(download_dir=str(self.root))
        with patch.object(common, "run_local", return_value=subprocess.CompletedProcess(
                [], 0, str(target) + "\n", "")) as run:
            self.assertEqual(common.resolve_local_repo(Path(target.name), options), target)
        self.assertIn(str(target), run.call_args.args[0])

    def test_destination_selection(self):
        options = common.CloneOptions(download_dir=str(self.root))
        self.assertEqual(common.resolve_dest("git@example.org:org/repo.git", None, options),
                         self.root / "repo")
        self.assertEqual(common.resolve_dest("https://example.org/repo.git", "local", options),
                         Path("local"))


class TerminalTests(TempCase):
    def test_noninteractive_branch_does_not_read_input(self):
        with patch.object(common.sys, "stdin", io.StringIO("ignored")), \
             patch("builtins.input", side_effect=AssertionError):
            self.assertEqual(common.prompt_branch("main"), "main")

    def test_bucket_refills_based_on_elapsed_time(self):
        with patch.object(common.time, "monotonic", side_effect=(0, 0, 0.1, 0.6)):
            bucket = common.TokenBucket(rate=2, capacity=1)
            self.assertTrue(bucket.take())
            self.assertFalse(bucket.take())
            self.assertTrue(bucket.take())
