import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import plc_environment as env


class EnvironmentTests(unittest.TestCase):
    def test_mega_package_and_existing_project(self):
        assets = Path(__file__).resolve().parents[1]
        archive, name = env.select_driver(assets, "mega")
        self.assertEqual(name, "MegaPower-PN-24")
        project = env.driver_manifest(archive)
        self.assertIn("Plc/Eclr/eCLR.img", project)
        self.assertIn("Io/Arp.Io.PnC/device-aruid-1.tic", project)
        self.assertIn("Io/Arp.Io.PnC/device-aruid-2.tic", project)
        self.assertIn("Io/Arp.Io.PnC/device-aruid-3.tic", project)
        deps = self.prepare("cp310")
        (self.assets / archive.name).write_bytes(archive.read_bytes())
        info = dict(self.info, runtime="24.0.9.163", entry="PCWE", project=project)
        profile = env.detect_environment(self.client, self.assets, info=info, project="mega")
        self.assertEqual((profile[0], profile[2]), (deps, True))
        info["project"] = {"old": "changed"}
        self.assertFalse(env.detect_environment(self.client, self.assets, info=info,
                                               allow_mismatch=True, project="mega")[2])
        with self.assertRaises(RuntimeError):
            env.select_runtime(dict(info, model="AXC F 2152", machine="armv7l"), self.assets, "mega")
        self.client.open_sftp.assert_not_called()

    def test_no_mega_package_as_hyper(self):
        package = Path(__file__).resolve().parents[1] / "mega-3152-bess.tar.gz"
        (self.assets / "release.tar.gz").write_bytes(package.read_bytes())
        with self.assertRaisesRegex(RuntimeError, "Incorrect CAN driver"):
            env.select_driver(self.assets, "hyper")

    def test_four_station_mega_package_is_selected(self):
        assets = Path(__file__).resolve().parents[1]
        archive, name = env.select_driver(assets, "mega", 4)
        self.assertEqual(archive.name, "mega-3152-bess-4.tar.gz")
        self.assertEqual(name, "MegaPower-PN-24-UpgradeFilter")
        project = env.driver_manifest(archive)
        for station in range(1, 5):
            self.assertIn(f"Io/Arp.Io.PnC/device-aruid-{station}.tic", project)

    def test_runtime_23_and_24_are_accepted(self):
        deps = self.prepare("cp310")
        for project in ("mega", "hyper"):
            for runtime in ("23.0.2", "23.0.2.42", "24.0.8", "24.0.8.35", "24.0.9.163"):
                selected, _ = env.select_runtime(dict(self.info, runtime=runtime), self.assets, project)
                self.assertEqual(selected, deps)
        with self.assertRaises(RuntimeError):
            env.select_runtime(dict(self.info, runtime="25.0.0"), self.assets, "mega")

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.assets = Path(folder.name)
        self.info = dict(python="3.10.5", impl="cpython", flags="", machine="x86_64", bits=64,
                         platform="linux", runtime="26.0.5.107", libc="glibc 2.31",
                         model="AXC F 3152", entry="Default", project={})
        self.client = Mock()

    def prepare(self, tag):
        folder = self.assets if tag == "cp312" else self.assets / "runtimes" / tag
        folder.mkdir(exist_ok=True, parents=True)
        for name in ("dependencies.tar.gz", "dependencies.json"):
            (folder / name).touch()
        return folder

    def probe(self, **overrides):
        message = "Welcome\nCANLOADER_ENV " + json.dumps(dict(self.info, **overrides))
        self.client.exec_command.return_value = (None, io.BytesIO(message.encode()), io.BytesIO())
        return env.detect_environment(self.client, self.assets)

    def test_offline_selection(self):
        for minor in range(9, 14):
            folder = self.prepare(f"cp3{minor}")
            deps, _, active = self.probe(python=f"3.{minor}.1")
            self.assertEqual(deps, folder)
            self.assertFalse(active)
        self.client.open_sftp.assert_not_called()

    def test_no_fallback(self):
        self.prepare("cp312")
        with self.assertRaisesRegex(RuntimeError, "cp310"):
            self.probe()
        self.prepare("cp310")
        for change in (dict(flags="t"), dict(python="3.8"), dict(machine="armv7l"),
                       dict(libc="glibc 2.16"), dict(bits=32), dict(runtime="25.0"), dict(model="?")):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.probe(**change)

    def test_project_conflict(self):
        self.prepare("cp310")
        with patch.object(env, "driver_manifest", return_value={"a": "1", "b": "2"}):
            self.assertTrue(self.probe(entry="PCWE", project={"a":"1", "b":"2"})[2])
            with self.assertRaisesRegex(RuntimeError, "missing 1, extra 1, changed 1"):
                self.probe(entry="PCWE", project={"a":"2", "c":"3"})
            with self.assertRaisesRegex(RuntimeError, "conflict"):
                self.probe(entry="Default", project={"a":"1", "b":"2"})
        self.client.open_sftp.assert_not_called()

    def test_missing_interpreter(self):
        self.client.exec_command.return_value = (None, io.BytesIO(), io.BytesIO(b"python3 unavailable"))
        with self.assertRaisesRegex(RuntimeError, "python3 unavailable"):
            env.detect_environment(self.client, self.assets)
