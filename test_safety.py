import ast
import base64
import ctypes
import json
import os
import re
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import zipfile
from types import SimpleNamespace
from unittest import mock

from PyQt5.QtGui import QMouseEvent

import main


TEST_TMP_ROOT = r'D:\tmp' if os.path.isdir(r'D:\tmp') else None


def read_text(path):
    with open(path, encoding='utf-8') as stream:
        return stream.read()


class ProjectVersionTests(unittest.TestCase):
    def test_runtime_version_matches_project_metadata_and_readme(self):
        project_root = os.path.dirname(os.path.abspath(main.__file__))
        pyproject = read_text(os.path.join(project_root, 'pyproject.toml'))
        readme = read_text(os.path.join(project_root, 'README.md'))

        project_match = re.search(
            r'(?ms)^\[project\]\s*$.*?^version\s*=\s*"([^"]+)"\s*$',
            pyproject,
        )
        readme_match = re.search(
            r'(?m)^\*\*版本\s+([0-9]+\.[0-9]+\.[0-9]+)\*\*\s*$',
            readme,
        )
        self.assertIsNotNone(project_match)
        self.assertIsNotNone(readme_match)
        self.assertEqual(main.APP_VERSION, project_match.group(1))
        self.assertEqual(main.APP_VERSION, readme_match.group(1))

    def test_main_has_no_bare_except_handlers(self):
        source = read_text(os.path.abspath(main.__file__))
        tree = ast.parse(source, filename=main.__file__)
        bare_handlers = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.ExceptHandler) and node.type is None
        ]
        self.assertEqual(bare_handlers, [])

    def test_project_regex_validation_contract(self):
        """自定义正则校验契约：默认规则与可选组可保存；嵌套重复量词（ReDoS 高危）被拒绝；组 1 非数字被拒绝。"""
        ok, err = main._validate_project_regex(main.DEFAULT_MB_RE_TEXT)
        self.assertTrue(ok, err)
        ok, err = main._validate_project_regex(main.DEFAULT_DB_RE_TEXT)
        self.assertTrue(ok, err)
        # 可选组（? 为 0/1 次，无组合爆炸）应放行
        ok, err = main._validate_project_regex(r'^S(\d{3,4})(-\d+)?$')
        self.assertTrue(ok, err)
        ok, err = main._validate_project_regex(r'^S(\d{3,4})(?:-(.*))?$')
        self.assertTrue(ok, err)
        # 嵌套重复量词：灾难性回溯高危，拒绝
        ok, err = main._validate_project_regex(r'^(a+)+$')
        self.assertFalse(ok)
        self.assertIn('回溯', err)
        ok, err = main._validate_project_regex(r'^(a|aa)+$')
        self.assertFalse(ok)
        ok, err = main._validate_project_regex(r'^(a.*)+$')
        self.assertFalse(ok)
        ok, err = main._validate_project_regex(r'^S([A-Za-z]+)$')
        self.assertFalse(ok)
        self.assertIn('纯数字', err)
        ok, err = main._validate_project_regex(r'^S(1000)$')
        self.assertTrue(ok, err)


class NewProjectDefaultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def test_dialog_and_config_fallback_use_user_home(self):
        expected_home = os.path.expanduser('~')
        dialog = main.NewProjectDialog(default_folder=None)
        self.assertEqual(dialog.target_folder, expected_home)
        dialog.deleteLater()
        captured = {}

        def capture_settings(path, data, make_hidden=True):
            captured['path'] = path
            captured['data'] = data
            return True

        window = SimpleNamespace(
            CONFIG_FILE=os.path.join(expected_home, 'unused-settings.json'),
            safe_write_json=capture_settings,
        )
        self.assertTrue(main.MainWindow.save_settings_to_file(window, []))
        self.assertEqual(
            captured['data']['default_new_project_folder'],
            expected_home,
        )


class PersistedPathTests(unittest.TestCase):
    def test_slash_variants_share_a_windows_identity(self):
        with tempfile.TemporaryDirectory() as root:
            backslash = main._normalize_persisted_path(root)
            slash = backslash.replace('\\', '/')
            self.assertEqual(main._path_identity(backslash), main._path_identity(slash))
            self.assertTrue(main._same_path(backslash, slash))

    def test_persisted_path_lists_keep_first_duplicate(self):
        with tempfile.TemporaryDirectory() as root:
            slash = root.replace('\\', '/')
            self.assertEqual(
                main._normalize_named_paths([('首次名称', root), ('重复名称', slash)]),
                [('首次名称', main._normalize_persisted_path(root))],
            )
            self.assertEqual(
                main._normalize_quick_access_paths([('首次', root, True), ('重复', slash, False)]),
                [('首次', main._normalize_persisted_path(root), True)],
            )

    def test_comment_keys_are_normalized_and_deduplicated(self):
        with tempfile.TemporaryDirectory() as root:
            slash = root.replace('\\', '/')
            comments = main._normalize_comments_map({root: '首次注释', slash: '重复注释'})
            self.assertEqual(comments, {main._normalize_persisted_path(root): '首次注释'})


class PreviewResourceTests(unittest.TestCase):
    def test_pdf_preview_closes_its_file_stream(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'sample.pdf')
            with open(path, 'wb') as stream:
                stream.write(b'%PDF-1.4\n')
            reader_factory = mock.Mock(return_value=SimpleNamespace(pages=[]))
            window = SimpleNamespace(preview_tab=mock.Mock())
            with mock.patch.object(main, 'PdfReader', reader_factory):
                main.MainWindow._preview_pdf(window, path)
            self.assertTrue(reader_factory.call_args.args[0].closed)

    def test_excel_preview_closes_workbook(self):
        workbook = mock.Mock(sheetnames=[])
        window = SimpleNamespace(preview_tab=mock.Mock())
        with mock.patch.object(main, 'load_workbook', return_value=workbook):
            main.MainWindow._preview_excel(window, 'sample.xlsx', '.xlsx')
        workbook.close.assert_called_once_with()

    def test_xls_preview_releases_resources(self):
        workbook = mock.Mock(nsheets=0)
        fake_xlrd = mock.Mock(open_workbook=mock.Mock(return_value=workbook))
        window = SimpleNamespace(preview_tab=mock.Mock())
        with mock.patch.object(main, 'xlrd', fake_xlrd):
            main.MainWindow._preview_excel(window, 'sample.xls', '.xls')
        workbook.release_resources.assert_called_once_with()

    def test_settings_dialog_default_path_area_fits_four_rows(self):
        app = main.QApplication.instance() or main.QApplication([])
        dialog = main.SettingsDialog([])
        expected = (
            dialog.path_list.horizontalHeader().height()
            + dialog.path_list.verticalHeader().defaultSectionSize() * 4
            + dialog.path_list.frameWidth() * 2
        )
        self.assertGreaterEqual(dialog.width(), 620)
        self.assertGreaterEqual(dialog.height(), 540)
        self.assertGreaterEqual(dialog.path_list.minimumHeight(), expected)
        dialog.deleteLater()
        app.processEvents()


class ExclusiveFileCopyTests(unittest.TestCase):
    def test_copy_and_zip_reject_changes_even_with_preserved_timestamp(self):
        for mode in ('copy', 'zip'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as root:
                path = os.path.join(root, 'board.dsn')
                with open(path, 'wb') as stream:
                    stream.write(b'A' * (2 * 1024 * 1024))
                before = os.stat(path)
                calls = []

                def check_cancel():
                    calls.append(True)
                    if len(calls) == 2:
                        with open(path, 'r+b') as stream:
                            stream.write(b'B' * (2 * 1024 * 1024))
                        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                    return False

                with self.assertRaisesRegex(OSError, '变化'):
                    if mode == 'copy':
                        main._copy_file_exclusive(path, path + '.copy', check_cancel)
                    else:
                        stable_copy = main._copy_stable_content

                        def changing_copy(source, destination, canceled, snapshot):
                            stable_copy(source, destination, check_cancel, snapshot)

                        with mock.patch.object(main, '_copy_stable_content', side_effect=changing_copy):
                            main.MainWindow._build_zip_file(
                                ZipCreationTests()._stub(), root, 'out', [path], root, lambda: False,
                            )
                self.assertFalse(os.path.exists(path + '.copy'))
                self.assertFalse(os.path.exists(os.path.join(root, 'out.zip')))
                self.assertFalse(any(name.endswith('.tmp') for name in os.listdir(root)))

    def test_existing_destination_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, 'source.txt')
            destination = os.path.join(root, 'destination.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('NEW')
            with open(destination, 'w', encoding='utf-8') as stream:
                stream.write('OLD')
            with self.assertRaises(FileExistsError):
                main._copy_file_exclusive(source, destination)
            self.assertEqual(read_text(destination), 'OLD')
            self.assertFalse(any(name.endswith(".tmp") for name in os.listdir(root)))

class PersistenceSafetyTests(unittest.TestCase):
    def _instance(self, root):
        window = SimpleNamespace(
            CONFIG_FILE=os.path.join(root, 'settings.json'),
            COMMENTS_FILE=os.path.join(root, 'comments.json'),
            _pending_load_warnings=[], _get_default_quick_access_paths=lambda: [],
            make_file_hidden=lambda path: None,
        )
        for name in ('_init_default_settings', '_backup_corrupt_file', 'safe_write_json', 'save_comments'):
            setattr(window, name, getattr(main.MainWindow, name).__get__(window))
        window.comments = main.MainWindow.load_comments(window)
        main.MainWindow.load_settings(window)
        return window

    def test_two_windows_merge_independent_comments_and_reject_conflict(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(main.QMessageBox, 'warning'):
            first, second = self._instance(root), self._instance(root)
            board = os.path.join(root, 'S100')
            card = os.path.join(root, 'M200')
            first.comments[board] = 'first'
            second.comments[card] = 'second'
            self.assertTrue(first.save_comments())
            self.assertTrue(second.save_comments())
            self.assertEqual(second.comments, {board: 'first', card: 'second'})
            first.comments[board] = 'new'
            self.assertTrue(first.save_comments())
            second.comments[board] = 'stale'
            self.assertFalse(second.save_comments())
            self.assertEqual(self._instance(root).comments, {board: 'new', card: 'second'})

    def test_locked_or_stale_settings_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as root:
            first, second = self._instance(root), self._instance(root)
            path = first.CONFIG_FILE
            lock = main.QLockFile(path + '.lock')
            self.assertTrue(lock.tryLock())
            try:
                self.assertFalse(first.safe_write_json(path, {}))
            finally:
                lock.unlock()
            self.assertTrue(first.safe_write_json(path, {'wizard_shown': True}))
            self.assertFalse(second.safe_write_json(path, {}))
            self.assertTrue(self._instance(root).wizard_shown)

    def test_settings_external_change_between_write_and_replace_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            window = self._instance(root)
            path = window.CONFIG_FILE
            original_fsync = os.fsync

            def inject_external(fd):
                original_fsync(fd)
                with open(path, 'w', encoding='utf-8') as stream:
                    json.dump({'external': True}, stream)

            with mock.patch.object(main.os, 'fsync', side_effect=inject_external):
                self.assertFalse(window.safe_write_json(path, {'wizard_shown': True}))
            with open(path, encoding='utf-8') as stream:
                self.assertEqual(json.load(stream), {'external': True})
            self.assertIn('未覆盖', window._save_error)
            self.assertEqual(
                [name for name in os.listdir(root) if name.startswith('.seavo-json-')],
                [],
            )

    def test_settings_external_delete_between_write_and_replace_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            window = self._instance(root)
            path = window.CONFIG_FILE
            with open(path, 'w', encoding='utf-8') as stream:
                json.dump({'project_paths': []}, stream)
            window = self._instance(root)
            original_fsync = os.fsync

            def delete_external(fd):
                original_fsync(fd)
                os.remove(path)

            with mock.patch.object(main.os, 'fsync', side_effect=delete_external):
                self.assertFalse(window.safe_write_json(path, {'wizard_shown': True}))
            self.assertFalse(os.path.exists(path))
            self.assertIn('未覆盖', window._save_error)

    def test_comments_external_new_key_is_merged_before_replace(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(main.QMessageBox, 'warning'):
            window = self._instance(root)
            board = os.path.join(root, 'S100')
            card = os.path.join(root, 'M200')
            original_fsync = os.fsync

            def inject_external(fd):
                original_fsync(fd)
                with open(window.COMMENTS_FILE, 'w', encoding='utf-8') as stream:
                    json.dump({card: 'external'}, stream, ensure_ascii=False)

            with mock.patch.object(main.os, 'fsync', side_effect=inject_external):
                self.assertTrue(
                    window.safe_write_json(window.COMMENTS_FILE, {board: 'local'})
                )
            with open(window.COMMENTS_FILE, encoding='utf-8') as stream:
                saved = json.load(stream)
            self.assertEqual(saved.get(card), 'external')
            self.assertEqual(saved.get(board), 'local')

    def test_comments_external_same_key_conflict_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(main.QMessageBox, 'warning'):
            window = self._instance(root)
            board = os.path.join(root, 'S100')
            original_fsync = os.fsync

            def inject_external(fd):
                original_fsync(fd)
                with open(window.COMMENTS_FILE, 'w', encoding='utf-8') as stream:
                    json.dump({board: 'external'}, stream, ensure_ascii=False)

            with mock.patch.object(main.os, 'fsync', side_effect=inject_external):
                self.assertFalse(
                    window.safe_write_json(window.COMMENTS_FILE, {board: 'local'})
                )
            with open(window.COMMENTS_FILE, encoding='utf-8') as stream:
                self.assertEqual(json.load(stream), {board: 'external'})
            self.assertEqual(
                [name for name in os.listdir(root) if name.startswith('.seavo-json-')],
                [],
            )

    def test_comments_external_delete_is_not_recreated(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(main.QMessageBox, 'warning'):
            board = os.path.join(root, 'S100')
            window = self._instance(root)
            window.comments = {board: 'saved'}
            self.assertTrue(window.save_comments())
            original_fsync = os.fsync

            def delete_external(fd):
                original_fsync(fd)
                os.remove(window.COMMENTS_FILE)

            with mock.patch.object(main.os, 'fsync', side_effect=delete_external):
                self.assertFalse(
                    window.safe_write_json(window.COMMENTS_FILE, {board: 'new'})
                )
            self.assertFalse(os.path.exists(window.COMMENTS_FILE))
            self.assertIn('未覆盖', window._save_error)

    def test_wrong_json_shape_is_backed_up_before_recovery(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ('comments.json', 'settings.json'):
                with open(os.path.join(root, name), 'wb') as stream:
                    stream.write(b'[{"key":42}]')
            window = self._instance(root)
            self.assertEqual(len(window._pending_load_warnings), 2)
            for path in (window.COMMENTS_FILE, window.CONFIG_FILE):
                self.assertEqual(read_text(path + '.bak'), '[{"key":42}]')
                self.assertFalse(os.path.exists(path))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows 文件属性')
    def test_failed_replace_preserves_readonly_json(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'settings.json')
            with open(path, 'wb') as stream:
                stream.write(b'{}')
            os.chmod(path, stat.S_IREAD)
            try:
                with mock.patch.object(os, 'replace', side_effect=PermissionError('locked')):
                    self.assertFalse(main.MainWindow.safe_write_json(mock.Mock(), path, {'new': True}))
                self.assertTrue(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
                self.assertEqual(read_text(path), '{}')
                self.assertEqual(os.listdir(root), ['settings.json'])
            finally:
                os.chmod(path, stat.S_IWRITE)

    def test_comments_save_is_blocked_after_read_failure(self):
        stub = SimpleNamespace(_comments_load_failed=True, comments={'a': 'b'})
        stub.safe_write_json = mock.Mock(return_value=True)
        stub.save_comments = main.MainWindow.save_comments.__get__(stub)
        with mock.patch.object(main.QMessageBox, 'warning') as warning:
            self.assertFalse(stub.save_comments())
        stub.safe_write_json.assert_not_called()
        warning.assert_called_once()

    def test_safe_write_json_leaves_no_predictable_temp_file(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'data.json')
            stub = SimpleNamespace(make_file_hidden=lambda *args: None)
            stub.safe_write_json = main.MainWindow.safe_write_json.__get__(stub)
            self.assertTrue(stub.safe_write_json(path, {'value': 1}))
            self.assertTrue(stub.safe_write_json(path, {'value': 2}))
            with open(path, encoding="utf-8") as stream:
                self.assertEqual(json.load(stream), {"value": 2})
            self.assertFalse(any(name.endswith('.tmp') for name in os.listdir(root)))

class PersistenceBackupFailureTests(unittest.TestCase):
    def test_comments_backup_failure_blocks_overwrite(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'seavo_comments.json')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('{broken json')
            stub = SimpleNamespace(
                COMMENTS_FILE=path,
                _pending_load_warnings=[],
                _comments_load_failed=False,
            )
            stub._backup_corrupt_file = main.MainWindow._backup_corrupt_file.__get__(stub)
            stub.load_comments = main.MainWindow.load_comments.__get__(stub)
            with mock.patch.object(main.os, 'rename', side_effect=PermissionError('backup failed')):
                self.assertEqual(stub.load_comments(), {})
            self.assertTrue(stub._comments_load_failed)

    def test_settings_backup_failure_blocks_overwrite(self):
        class Harness:
            _init_default_settings = main.MainWindow._init_default_settings
            load_settings = main.MainWindow.load_settings
            save_settings_to_file = main.MainWindow.save_settings_to_file

            def __init__(self, config_file):
                self.CONFIG_FILE = config_file
                self._pending_load_warnings = []

            def _get_default_quick_access_paths(self):
                return []

            def _backup_corrupt_file(self, _path):
                return None

        with tempfile.TemporaryDirectory() as root:
            config_file = os.path.join(root, 'seavoexplorer.json')
            with open(config_file, 'w', encoding='utf-8') as stream:
                stream.write('{broken json')
            harness = Harness(config_file)
            with mock.patch.object(main.os, 'replace', side_effect=PermissionError('backup failed')):
                harness.load_settings()
            self.assertTrue(harness._settings_load_failed)
            harness.safe_write_json = mock.Mock(return_value=True)
            with mock.patch.object(main.QMessageBox, 'warning'):
                self.assertFalse(harness.save_settings_to_file([], False))
            harness.safe_write_json.assert_not_called()


class ProxySupportTests(unittest.TestCase):
    def test_windows_proxy_bypass_matches_only_configured_hosts(self):
        bypass = '<local>;*.example.test;127.0.0.1'
        for host in ('intranet', 'docs.example.test', '127.0.0.1'):
            self.assertTrue(main._matches_windows_proxy_bypass('https://' + host, bypass))
        self.assertFalse(main._matches_windows_proxy_bypass('https://example.invalid', bypass))

    def test_parse_proxy_list(self):
        proxies = main._parse_proxy_list('http=127.0.0.1:7897;https=127.0.0.1:7898')
        self.assertEqual(proxies['http'], 'http://127.0.0.1:7897')
        self.assertEqual(proxies['https'], 'http://127.0.0.1:7898')

    def test_rejects_non_http_network_url(self):
        with self.assertRaises(ValueError):
            main._urlopen_with_proxy(main.urllib.request.Request('file:///tmp/test'), timeout=1)

    def test_urlopen_uses_explicit_proxy_opener(self):
        request = main.urllib.request.Request('https://example.invalid/file')
        opener = mock.Mock()
        opener.open.return_value = SimpleNamespace()
        with mock.patch.object(main, '_get_proxy_map_for_url', return_value={'https': 'http://127.0.0.1:7897'}):
            with mock.patch.object(main.urllib.request, 'build_opener', return_value=opener) as build:
                main._urlopen_with_proxy(request, timeout=5)
        build.assert_called_once()
        opener.open.assert_called_once_with(request, timeout=5)

    def test_winhttp_autoproxy_options_matches_windows_abi(self):
        from ctypes import wintypes

        _ie_cls, options_cls, info_cls = main._winhttp_ctypes()
        self.assertEqual(
            [name for name, _typ in options_cls._fields_],
            [
                'dwFlags',
                'dwAutoDetectFlags',
                'lpszAutoConfigUrl',
                'lpvReserved',
                'dwReserved',
                'fAutoLogonIfChallenged',
            ],
        )
        fields = dict(options_cls._fields_)
        self.assertIs(fields['lpvReserved'], ctypes.c_void_p)
        self.assertIs(fields['fAutoLogonIfChallenged'], wintypes.BOOL)
        self.assertIs(fields['dwReserved'], wintypes.DWORD)
        self.assertEqual(
            [name for name, _typ in info_cls._fields_],
            ['dwAccessType', 'lpszProxy', 'lpszProxyBypass'],
        )
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(options_cls), 32)
            self.assertEqual(options_cls.lpvReserved.offset, 16)
            self.assertEqual(options_cls.dwReserved.offset, 24)
            self.assertEqual(options_cls.fAutoLogonIfChallenged.offset, 28)

    def test_winhttp_autoproxy_options_keep_reserved_zero(self):
        _ie_cls, options_cls, _info_cls = main._winhttp_ctypes()
        pac = main._fill_winhttp_autoproxy_options(options_cls(), 'http://proxy.example/wpad.dat')
        self.assertEqual(pac.dwFlags, 0x00000002)
        self.assertEqual(pac.lpszAutoConfigUrl, 'http://proxy.example/wpad.dat')
        self.assertEqual(pac.dwAutoDetectFlags, 0)
        self.assertFalse(pac.lpvReserved)
        self.assertEqual(pac.dwReserved, 0)
        self.assertFalse(pac.fAutoLogonIfChallenged)
        detect = main._fill_winhttp_autoproxy_options(options_cls(), '')
        self.assertEqual(detect.dwFlags, 0x00000001)
        self.assertEqual(detect.dwAutoDetectFlags, 0x00000003)
        self.assertFalse(detect.lpvReserved)
        self.assertEqual(detect.dwReserved, 0)
        self.assertFalse(detect.fAutoLogonIfChallenged)

    def test_get_windows_proxy_passes_sdk_pac_options(self):
        if sys.platform != 'win32':
            self.skipTest('WinHTTP is Windows-only')
        ie_cls, options_cls, _info_cls = main._winhttp_ctypes()
        captured = {}

        def fake_ie(ptr):
            config = ctypes.cast(ptr, ctypes.POINTER(ie_cls)).contents
            config.fAutoDetect = 1
            return 1

        def fake_get_proxy(session, url, options_ptr, info_ptr):
            options = ctypes.cast(options_ptr, ctypes.POINTER(options_cls)).contents
            captured['names'] = [name for name, _typ in type(options)._fields_]
            captured['dwFlags'] = int(options.dwFlags)
            captured['dwAutoDetectFlags'] = int(options.dwAutoDetectFlags)
            captured['dwReserved'] = int(options.dwReserved)
            captured['lpvReserved'] = options.lpvReserved
            captured['fAutoLogonIfChallenged'] = bool(options.fAutoLogonIfChallenged)
            captured['size'] = ctypes.sizeof(type(options))
            return 0

        fake_winhttp = mock.Mock()
        fake_winhttp.WinHttpGetIEProxyConfigForCurrentUser.side_effect = fake_ie
        fake_winhttp.WinHttpOpen.return_value = 11
        fake_winhttp.WinHttpGetProxyForUrl.side_effect = fake_get_proxy
        fake_winhttp.WinHttpCloseHandle.return_value = 1
        fake_kernel32 = mock.Mock()
        fake_windll = SimpleNamespace(winhttp=fake_winhttp, kernel32=fake_kernel32)
        with mock.patch.object(main.ctypes, 'windll', fake_windll):
            result = main._get_windows_proxy_for_url('https://example.invalid/update')
        self.assertEqual(result, {})
        self.assertEqual(captured['names'][3], 'lpvReserved')
        self.assertEqual(captured['dwFlags'], 0x00000001)
        self.assertEqual(captured['dwAutoDetectFlags'], 0x00000003)
        self.assertFalse(captured['lpvReserved'])
        self.assertEqual(captured['dwReserved'], 0)
        self.assertFalse(captured['fAutoLogonIfChallenged'])
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(captured['size'], 32)


class DefaultQuickAccessTests(unittest.TestCase):
    def test_downloads_shortcut_uses_known_folder_helper(self):
        with mock.patch.object(main, '_get_downloads_directory', return_value=r'D:\Downloads'):
            with mock.patch.object(main.os.path, 'exists', return_value=True):
                paths = main.MainWindow._get_default_quick_access_paths(object())
        self.assertIn(('下载', r'D:\Downloads', False), paths)

    def test_missing_downloads_directory_is_omitted(self):
        with mock.patch.object(main, '_get_downloads_directory', return_value=r'Z:\missing-downloads'):
            with mock.patch.object(main.os.path, 'exists', return_value=False):
                paths = main.MainWindow._get_default_quick_access_paths(object())
        self.assertFalse(any(item[0] == '下载' for item in paths))

    def test_downloads_directory_is_not_the_user_profile(self):
        path = main._get_downloads_directory()
        if not path:
            self.skipTest('本机没有可用的下载目录')
        self.assertNotEqual(
            os.path.normcase(os.path.abspath(path)),
            os.path.normcase(os.path.abspath(os.path.expanduser('~'))),
        )
        self.assertTrue(os.path.isdir(path))


class SaveFileVersionTests(unittest.TestCase):
    def _save_version_with_files(self, filenames):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, 'board.dsn')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('source')
            for filename in filenames:
                with open(os.path.join(root, filename), 'w', encoding='utf-8') as stream:
                    stream.write(filename)
            status = mock.Mock()
            window = SimpleNamespace(statusBar=lambda: status)
            main.MainWindow.save_file_version(window, source)
            messages = status.showMessage.call_args_list
            self.assertTrue(messages)
            return messages[-1].args[0], set(os.listdir(root))

    def test_version_sort_ignores_case_of_name_suffix_and_extension(self):
        today = time.strftime('%Y%m%d')
        message, filenames = self._save_version_with_files([f'BOARD_{today}C.DSN'])
        self.assertIn(f'board_{today}d.dsn', filenames)
        self.assertIn(f'board_{today}d.dsn', message)

    def test_only_c_version_continues_with_d(self):
        today = time.strftime('%Y%m%d')
        message, filenames = self._save_version_with_files([f'board_{today}c.dsn'])
        self.assertIn(f'board_{today}d.dsn', message)
        self.assertIn(f'board_{today}d.dsn', filenames)
        self.assertNotIn(f'board_{today}.dsn', filenames)
        self.assertNotIn(f'board_{today}a.dsn', filenames)
        self.assertNotIn(f'board_{today}b.dsn', filenames)

    def test_non_contiguous_versions_continue_after_maximum(self):
        today = time.strftime('%Y%m%d')
        message, filenames = self._save_version_with_files([
            f'board_{today}.dsn',
            f'board_{today}b.dsn',
            f'board_{today}d.dsn',
        ])
        self.assertIn(f'board_{today}e.dsn', message)
        self.assertIn(f'board_{today}e.dsn', filenames)
        self.assertNotIn(f'board_{today}a.dsn', filenames)
        self.assertNotIn(f'board_{today}c.dsn', filenames)

    def test_after_z_continues_with_double_letter(self):
        """a-z 用完后继续 aa-zz，绝不生成 '{'/'|' 等非法字符或静默覆盖（P0-1 回归）。"""
        today = time.strftime('%Y%m%d')
        existing = [f'board_{today}.dsn'] + [
            f'board_{today}{chr(ord("a") + i)}.dsn' for i in range(26)
        ]
        message, filenames = self._save_version_with_files(existing)
        self.assertIn(f'board_{today}aa.dsn', message)
        self.assertIn(f'board_{today}aa.dsn', filenames)
        self.assertFalse(any('{' in name for name in filenames))
        self.assertFalse(any('|' in name for name in filenames))

    @unittest.skipUnless(sys.platform == 'win32', '仅 Windows 文件系统大小写不敏感，行为与其他平台不同')
    def test_uppercase_variant_is_not_overwritten(self):
        """Windows 大小写不敏感：已有大写 A 版本时跳过 a，且原文件内容不被覆盖（P0-1 回归）。"""
        today = time.strftime('%Y%m%d')
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, 'board.dsn')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('source')
            uppercase = f'board_{today}A.dsn'
            for filename in (f'board_{today}.dsn', uppercase):
                with open(os.path.join(root, filename), 'w', encoding='utf-8') as stream:
                    stream.write(filename)
            status = mock.Mock()
            window = SimpleNamespace(statusBar=lambda: status)
            main.MainWindow.save_file_version(window, source)
            message = status.showMessage.call_args_list[-1].args[0]
            self.assertIn(f'board_{today}b.dsn', message)
            self.assertEqual(read_text(os.path.join(root, uppercase)), uppercase)

    def test_version_limit_rejects_without_overwrite(self):
        """后缀全部占用（0-702）时明确提示且不产生新文件、不覆盖（P0-1 回归）。"""
        today = time.strftime('%Y%m%d')
        suffixes = [''] + [main._version_suffix_from_rank(r) for r in range(1, 703)]
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, 'board.dsn')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('source')
            for suffix in suffixes:
                with open(os.path.join(root, f'board_{today}{suffix}.dsn'), 'w', encoding='utf-8') as stream:
                    stream.write('v')
            before = set(os.listdir(root))
            status = mock.Mock()
            window = SimpleNamespace(statusBar=lambda: status)
            with mock.patch.object(main.QMessageBox, 'warning') as warn_mock:
                main.MainWindow.save_file_version(window, source)
            warn_mock.assert_called()
            self.assertEqual(set(os.listdir(root)), before)


class ExternalClipboardTests(unittest.TestCase):
    def test_local_urls_from_system_clipboard_are_paste_sources(self):
        with tempfile.TemporaryDirectory() as root:
            source_file = os.path.join(root, 'external.txt')
            source_dir = os.path.join(root, 'external-folder')
            with open(source_file, 'w', encoding='utf-8') as stream:
                stream.write('external')
            os.makedirs(source_dir)
            mime_data = SimpleNamespace(
                hasUrls=lambda: True,
                urls=lambda: [
                    main.QUrl.fromLocalFile(source_file),
                    main.QUrl.fromLocalFile(source_dir),
                    main.QUrl('https://example.invalid/ignored.txt'),
                ],
            )
            clipboard = SimpleNamespace(mimeData=lambda: mime_data)
            window = SimpleNamespace(clipboard_paths=[], clipboard_path=None)
            with mock.patch.object(main.QApplication, 'clipboard', return_value=clipboard):
                sources = main.MainWindow._get_clipboard_source_paths(window)
            self.assertEqual(sources, [source_file, source_dir])

    def test_system_clipboard_takes_precedence_over_stale_internal_paths(self):
        with tempfile.TemporaryDirectory() as root:
            external = os.path.join(root, 'external.txt')
            internal = os.path.join(root, 'internal.txt')
            for path in (external, internal):
                with open(path, 'w', encoding='utf-8') as stream:
                    stream.write(path)
            mime_data = SimpleNamespace(
                hasUrls=lambda: True,
                urls=lambda: [main.QUrl.fromLocalFile(external)],
            )
            clipboard = SimpleNamespace(mimeData=lambda: mime_data)
            window = SimpleNamespace(clipboard_paths=[internal], clipboard_path=internal)
            with mock.patch.object(main.QApplication, 'clipboard', return_value=clipboard):
                sources = main.MainWindow._get_clipboard_source_paths(window)
            self.assertEqual(sources, [external])


class BreadcrumbNavigationTests(unittest.TestCase):
    def test_double_click_opens_root_or_child_without_tree_navigation(self):
        with tempfile.TemporaryDirectory() as root:
            child = os.path.join(root, 'child')
            os.makedirs(child)
            opened = mock.Mock()
            window = SimpleNamespace(
                current_folder=root,
                _open_with_shell=opened,
                _rebuild_breadcrumb=mock.Mock(),
            )
            main.MainWindow._on_breadcrumb_double_clicked(window, root)
            main.MainWindow._on_breadcrumb_double_clicked(window, child)
            self.assertEqual(opened.call_args_list, [mock.call(root), mock.call(child)])

    def test_double_click_rejects_directory_outside_current_project(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            opened = mock.Mock()
            window = SimpleNamespace(
                current_folder=root,
                _open_with_shell=opened,
                _rebuild_breadcrumb=mock.Mock(),
            )
            main.MainWindow._on_breadcrumb_double_clicked(window, outside)
            opened.assert_not_called()


class QuickAccessDoubleClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def _create_buttons(self, parent, items):
        layout = main.QHBoxLayout(parent)
        add_button = main.QPushButton('+')
        layout.addWidget(add_button)
        stub = SimpleNamespace(
            quick_access_buttons=[],
            quick_access_paths=items,
            quick_access_add_btn=add_button,
            _show_quick_access_context_menu=mock.Mock(),
            _open_quick_access_external=mock.Mock(),
            _open_quick_access_path=mock.Mock(),
            _open_with_shell=mock.Mock(),
        )
        main.MainWindow._create_quick_access_buttons(stub, layout)
        return stub

    @staticmethod
    def _double_click_event(widget):
        return QMouseEvent(
            main.QEvent.MouseButtonDblClick,
            widget.rect().center(),
            main.Qt.LeftButton,
            main.Qt.LeftButton,
            main.Qt.NoModifier,
        )

    def _pump(self, milliseconds):
        deadline = time.monotonic() + milliseconds / 1000.0
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)

    def _send(self, widget, event_type):
        self.app.sendEvent(
            widget,
            QMouseEvent(
                event_type,
                widget.rect().center(),
                main.Qt.LeftButton,
                main.Qt.LeftButton,
                main.Qt.NoModifier,
            ),
        )

    def test_double_click_opens_folder_once_without_recursion(self):
        """双击普通快捷访问按钮只外开一次，不得因实例属性 monkeypatch 自我递归（v0.6.5 回归）。"""
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            parent = main.QWidget()
            stub = self._create_buttons(parent, [('临时项目', root, False)])
            button = stub.quick_access_buttons[0]
            try:
                button.mouseDoubleClickEvent(self._double_click_event(button))
            except RecursionError:
                self.fail('双击快捷访问按钮触发自我递归')
            self.assertEqual(stub._open_with_shell.call_args_list, [mock.call(root)])
            parent.deleteLater()

    def test_no_preview_double_click_opens_once(self):
        """不预览按钮：双击只外开一次（双击事件被吞），双击后单击仍可再次打开。"""
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            parent = main.QWidget()
            stub = self._create_buttons(parent, [('不预览', root, True)])
            button = stub.quick_access_buttons[0]
            external = stub._open_quick_access_external
            self._send(button, main.QEvent.MouseButtonPress)
            self._send(button, main.QEvent.MouseButtonRelease)
            self.assertEqual(external.call_count, 1)
            # 第二次按下被 Qt 标记为双击；随后的 release 不应再触发一次 clicked
            self._send(button, main.QEvent.MouseButtonDblClick)
            self._send(button, main.QEvent.MouseButtonRelease)
            self.assertEqual(external.call_count, 1)
            # 双击结束后下一次单击仍可再次打开
            self._send(button, main.QEvent.MouseButtonPress)
            self._send(button, main.QEvent.MouseButtonRelease)
            self.assertEqual(external.call_count, 2)
            parent.deleteLater()

    def test_double_click_suppresses_one_clicked_even_after_long_hold(self):
        """双击第二次 release 长按后才到达也只吞一次 clicked；release 丢失时下一次按下会清除残留。"""
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            parent = main.QWidget()
            stub = self._create_buttons(parent, [('临时项目', root, False)])
            button = stub.quick_access_buttons[0]
            nav = stub._open_quick_access_path
            event = self._double_click_event(button)
            button.mouseDoubleClickEvent(event)
            self.assertEqual(stub._open_with_shell.call_count, 1)
            self._pump(700)  # 第二次 release 晚到：旧的时间窗实现会在此失效
            button.clicked.emit(False)
            self._pump(self.app.doubleClickInterval() + 100)
            self.assertEqual(nav.call_count, 0)
            button.clicked.emit(False)
            self._pump(self.app.doubleClickInterval() + 100)
            self.assertEqual(nav.call_count, 1)
            # 第二次 release 丢失：下一次按下清除残留抑制，单击不被吞
            button.mouseDoubleClickEvent(event)
            button.pressed.emit()
            button.clicked.emit(False)
            self._pump(self.app.doubleClickInterval() + 100)
            self.assertEqual(nav.call_count, 2)
            parent.deleteLater()


class LabelClickBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def test_double_click_invokes_label_press_handler_once(self):
        """QLabel 绑定单击处理时，双击不得再额外触发一次 mousePressEvent。"""
        label = main.QLabel('目标文件夹')
        calls = []
        main._bind_label_click(label, lambda event: calls.append(event.type()))
        position = label.rect().center()
        for event_type in (main.QEvent.MouseButtonPress, main.QEvent.MouseButtonDblClick):
            self.app.sendEvent(
                label,
                QMouseEvent(
                    event_type,
                    position,
                    main.Qt.LeftButton,
                    main.Qt.LeftButton,
                    main.Qt.NoModifier,
                ),
            )
        self.assertEqual(len(calls), 1)

    def test_clickable_label_double_click_emits_once(self):
        """状态栏 _ClickableLabel：双击只发一次 clicked，下一次单击仍正常。"""
        label = main._ClickableLabel('统计')
        clicks = []
        label.clicked.connect(lambda: clicks.append(1))
        position = label.rect().center()

        def send(event_type):
            self.app.sendEvent(
                label,
                QMouseEvent(
                    event_type,
                    position,
                    main.Qt.LeftButton,
                    main.Qt.LeftButton,
                    main.Qt.NoModifier,
                ),
            )

        for event_type in (
            main.QEvent.MouseButtonPress,
            main.QEvent.MouseButtonRelease,
            main.QEvent.MouseButtonDblClick,
            main.QEvent.MouseButtonRelease,
        ):
            send(event_type)
        self.assertEqual(len(clicks), 1)
        send(main.QEvent.MouseButtonPress)
        send(main.QEvent.MouseButtonRelease)
        self.assertEqual(len(clicks), 2)


class TerminalSafetyTests(unittest.TestCase):
    def test_local_paths_are_not_embedded_in_powershell_or_cmd_commands(self):
        path = os.path.abspath(os.path.join(TEST_TMP_ROOT or os.getcwd(), "x'$(calc)&^% space"))
        candidates = main.MainWindow._terminal_launch_candidates(None, path)
        names = {name for name, _exe, _args, _cwd in candidates}
        self.assertIn('PowerShell', names)
        self.assertIn('命令提示符', names)

        for name, executable, args, working_directory in candidates:
            self.assertTrue(os.path.isabs(executable))
            if name == 'Windows 终端':
                self.assertEqual(args, ['-d', path])
                self.assertEqual(working_directory, path)
            elif name == 'PowerShell':
                self.assertNotIn('-Command', args)
                self.assertNotIn('-EncodedCommand', args)
                self.assertNotIn(path, subprocess.list2cmdline(args))
                self.assertEqual(working_directory, path)
            elif name == '命令提示符':
                self.assertEqual(args, ['/D'])
                self.assertNotIn(path, subprocess.list2cmdline(args))
                self.assertEqual(working_directory, path)

    def test_unc_path_is_encoded_for_powershell(self):
        path = "\\\\server\\share\\folder'$(calc)&^%"
        candidates = main.MainWindow._terminal_launch_candidates(None, path)
        powershell = next(item for item in candidates if item[0] == 'PowerShell')
        _name, _executable, args, _working_directory = powershell
        self.assertIn('-EncodedCommand', args)
        self.assertNotIn(path, ' '.join(args))
        script = base64.b64decode(args[-1]).decode('utf-16le')
        match = re.search(r"FromBase64String\('([^']+)'\)", script)
        self.assertIsNotNone(match)
        decoded_path = base64.b64decode(match.group(1)).decode('utf-8')
        self.assertEqual(decoded_path, path)
        self.assertNotIn('命令提示符', {item[0] for item in candidates})

    def test_powershell_and_cmd_inherit_selected_working_directory(self):
        system_root = os.environ.get('SystemRoot', r'C:\Windows')
        powershell = os.path.join(
            system_root,
            'System32',
            'WindowsPowerShell',
            'v1.0',
            'powershell.exe',
        )
        cmd = os.path.join(system_root, 'System32', 'cmd.exe')
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            selected = os.path.join(root, "x'$(calc)&^% space")
            os.mkdir(selected)
            ps_result = subprocess.run(
                [powershell, '-NoLogo', '-NoProfile', '-Command', '(Get-Location).Path'],
                cwd=selected,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=20,
            )
            cmd_result = subprocess.run(
                [cmd, '/D', '/C', 'cd'],
                cwd=selected,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=20,
            )
            self.assertEqual(ps_result.returncode, 0, ps_result.stderr)
            self.assertEqual(cmd_result.returncode, 0, cmd_result.stderr)
            self.assertEqual(os.path.normcase(ps_result.stdout.strip()), os.path.normcase(selected))
            self.assertEqual(os.path.normcase(cmd_result.stdout.strip()), os.path.normcase(selected))


class RecycleSafetyTests(unittest.TestCase):
    def test_replaced_path_during_delete_prompt_is_not_recycled(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'board.dsn')
            with open(path, 'wb') as stream:
                stream.write(b'original')

            def replace_target(parent, title, prompt, *args):
                self.assertIn(path, prompt)
                os.rename(path, path + '.bak')
                with open(path, 'wb') as stream:
                    stream.write(b'new')
                return main.QMessageBox.Yes

            backend = mock.Mock()
            with mock.patch.object(main.QMessageBox, 'question', side_effect=replace_target), \
                    mock.patch.object(main.QMessageBox, 'warning'), \
                    mock.patch.object(main, '_load_strict_recycle_backend', return_value=backend):
                self.assertFalse(main.MainWindow._move_paths_to_recycle(SimpleNamespace(), [path]))
            backend.assert_not_called()
            self.assertEqual(read_text(path), 'new')

    def test_backend_failure_never_deletes_source(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'keep.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('keep')

            def failing_backend(_path):
                raise OSError('simulated recycle failure')

            with self.assertRaises(OSError):
                main._send_path_to_recycle_strict(path, backend=failing_backend)
            self.assertTrue(os.path.exists(path))
            self.assertEqual(read_text(path), 'keep')

    def test_modern_backend_is_available(self):
        self.assertTrue(callable(main._load_strict_recycle_backend()))

    def test_os_error_is_classified_and_source_is_retained(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'keep.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('keep')

            def denied_backend(_path):
                raise PermissionError(13, 'access denied')

            window = SimpleNamespace()
            with mock.patch.object(
                main.QMessageBox,
                'question',
                return_value=main.QMessageBox.Yes,
            ):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    with mock.patch.object(
                        main,
                        '_load_strict_recycle_backend',
                        return_value=denied_backend,
                    ):
                        result = main.MainWindow._move_paths_to_recycle(window, [path])

            self.assertFalse(result)
            self.assertTrue(os.path.exists(path))
            message = warning.call_args.args[2]
            self.assertIn('系统错误 13', message)
            self.assertIn('access denied', message)


class SevenZipSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def test_dialog_round_trip_and_path_validation(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            missing = os.path.join(root, 'missing', '7z.exe')
            disabled = main.SevenZipSettingsDialog(missing, False)
            disabled.save_settings()
            saved_path, enabled = disabled.get_settings()
            self.assertEqual(saved_path, os.path.abspath(missing))
            self.assertFalse(enabled)
            disabled.deleteLater()

            invalid = main.SevenZipSettingsDialog(missing, True)
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                invalid.save_settings()
            warning.assert_called_once()
            self.assertEqual(invalid.result(), main.QDialog.Rejected)
            invalid.deleteLater()

            sevenzip = os.path.join(root, '7z.exe')
            with open(sevenzip, 'wb') as stream:
                stream.write(b'test')
            valid = main.SevenZipSettingsDialog(sevenzip, True)
            valid.save_settings()
            self.assertEqual(valid.get_settings(), (sevenzip, True))
            self.assertEqual(valid.result(), main.QDialog.Accepted)
            valid.deleteLater()

    def test_enable_setting_is_fail_closed_and_persisted(self):
        class SettingsHarness:
            _init_default_settings = main.MainWindow._init_default_settings
            load_settings = main.MainWindow.load_settings
            save_settings_to_file = main.MainWindow.save_settings_to_file

            def __init__(self, config_file):
                self.CONFIG_FILE = config_file
                self._pending_load_warnings = []

            def _get_default_quick_access_paths(self):
                return []

            def _backup_corrupt_file(self, _path):
                return None

        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            config_file = os.path.join(root, 'settings.json')
            harness = SettingsHarness(config_file)
            self.assertEqual(harness.load_settings(), [])
            self.assertFalse(harness.enable_7zip)

            old_path = os.path.join(root, 'old', '7z.exe')
            with open(config_file, 'w', encoding='utf-8') as stream:
                json.dump({'archive_tool_path': old_path}, stream)
            harness = SettingsHarness(config_file)
            harness.load_settings()
            self.assertEqual(harness.archive_tool_path, old_path)
            self.assertFalse(harness.enable_7zip)

            for stored_value, expected in ((True, True), (False, False), ('true', False), (1, False)):
                with self.subTest(stored_value=stored_value):
                    with open(config_file, 'w', encoding='utf-8') as stream:
                        json.dump({'enable_7zip': stored_value}, stream)
                    harness = SettingsHarness(config_file)
                    harness.load_settings()
                    self.assertIs(harness.enable_7zip, expected)

            harness = SettingsHarness(config_file)
            harness._init_default_settings()
            harness.enable_7zip = True
            captured = {}

            def capture_settings(path, data, make_hidden=True):
                captured['path'] = path
                captured['data'] = data
                return True

            harness.safe_write_json = capture_settings
            self.assertTrue(harness.save_settings_to_file([]))
            self.assertTrue(captured['data']['enable_7zip'])

    def test_settings_dialog_commits_only_after_successful_save(self):
        class WindowHarness:
            def __init__(self, save_result):
                self.archive_tool_path = 'old-path'
                self.enable_7zip = False
                self.settings = []
                self.include_subfolders = False
                self.save_result = save_result

            def save_settings_to_file(self, _settings, _include_subfolders):
                return self.save_result

        dialog = mock.Mock()
        dialog.exec_.return_value = True
        dialog.get_settings.return_value = ('new-path', True)
        window = WindowHarness(False)
        with mock.patch.object(main, 'SevenZipSettingsDialog', return_value=dialog):
            main.MainWindow.show_7zip_settings_dialog(window)
        self.assertEqual(window.archive_tool_path, 'old-path')
        self.assertFalse(window.enable_7zip)

        window = WindowHarness(True)
        with mock.patch.object(main, 'SevenZipSettingsDialog', return_value=dialog):
            with mock.patch.object(main.QMessageBox, 'information') as information:
                main.MainWindow.show_7zip_settings_dialog(window)
        self.assertEqual(window.archive_tool_path, 'new-path')
        self.assertTrue(window.enable_7zip)
        information.assert_called_once()

    def test_preview_gate_covers_rar_7z_and_keeps_zip_enabled(self):
        for ext in ('.rar', '.7z'):
            with self.subTest(ext=ext):
                hint = mock.Mock()
                archive_preview = mock.Mock()
                window = SimpleNamespace(
                    preview_button=mock.Mock(),
                    preview_tab=mock.Mock(),
                    image_scroll_area=mock.Mock(),
                    _preview_7z_disabled_hint=hint,
                    _preview_archive=archive_preview,
                )
                main.MainWindow._do_preview(window, 'sample' + ext)
                hint.assert_called_once_with('sample' + ext)
                archive_preview.assert_not_called()

        archive_preview = mock.Mock()
        enabled_window = SimpleNamespace(
            enable_7zip=True,
            preview_button=mock.Mock(),
            preview_tab=mock.Mock(),
            image_scroll_area=mock.Mock(),
            _preview_7z_disabled_hint=mock.Mock(),
            _preview_archive=archive_preview,
        )
        main.MainWindow._do_preview(enabled_window, 'sample.rar')
        archive_preview.assert_called_once_with('sample.rar', '.rar')

        zip_preview = mock.Mock()
        zip_window = SimpleNamespace(
            preview_button=mock.Mock(),
            preview_tab=mock.Mock(),
            image_scroll_area=mock.Mock(),
            _preview_7z_disabled_hint=mock.Mock(),
            _preview_archive=zip_preview,
        )
        main.MainWindow._do_preview(zip_window, 'sample.zip')
        zip_preview.assert_called_once_with('sample.zip', '.zip')

    def test_manual_preview_button_cannot_bypass_gate(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            archive = os.path.join(root, 'sample.rar')
            with open(archive, 'wb') as stream:
                stream.write(b'not opened by the preview gate')
            hint = mock.Mock()
            archive_preview = mock.Mock()
            window = SimpleNamespace(
                _manual_preview_path=archive,
                preview_button=mock.Mock(),
                preview_tab=mock.Mock(),
                image_scroll_area=mock.Mock(),
                _preview_7z_disabled_hint=hint,
                _preview_archive=archive_preview,
            )
            window._do_preview = lambda path: main.MainWindow._do_preview(window, path)
            main.MainWindow._on_preview_button_clicked(window)
            hint.assert_called_once_with(archive)
            archive_preview.assert_not_called()

    def test_disabled_hint_and_list_helper_do_not_start_7zip(self):
        preview_tab = mock.Mock()
        window = SimpleNamespace(preview_tab=preview_tab)
        main.MainWindow._preview_7z_disabled_hint(window, r'C:\unsafe\sample.rar')
        text = preview_tab.setPlainText.call_args.args[0]
        self.assertIn('尚未读取', text)
        self.assertIn('设置 → 7-Zip路径设置', text)
        self.assertIn('来源可信', text)

        blocked = SimpleNamespace(enable_7zip=False)
        with self.assertRaises(main.ArchiveSafetyError):
            main.MainWindow._list_archive_with_7z(blocked, 'sample.rar')

    def test_tool_lookup_never_executes_an_arbitrary_configured_exe(self):
        configured_path = os.path.abspath('not-7zip.exe')
        window = SimpleNamespace(archive_tool_path=configured_path)

        def only_arbitrary_exe_exists(path):
            return os.path.normcase(path) == os.path.normcase(configured_path)

        with mock.patch.object(main.os.path, 'isfile', side_effect=only_arbitrary_exe_exists):
            self.assertIsNone(main.MainWindow._find_7z_tool(window))

    def test_extract_refuses_rar_and_7z_until_enabled(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            archive = os.path.join(root, 'sample.7z')
            with open(archive, 'wb') as stream:
                stream.write(b'not a real archive')
            window = SimpleNamespace(
                enable_7zip=False,
                _find_7z_tool=mock.Mock(return_value=os.path.join(root, '7z.exe')),
            )
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                main.MainWindow.smart_extract(window, archive)
            window._find_7z_tool.assert_not_called()
            self.assertIn('尚未启用', warning.call_args.args[2])


class PreviewButtonFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def test_busy_preview_runs_only_latest_waiting_request(self):
        class Window(main.MainWindow):
            def __init__(self):
                main.QMainWindow.__init__(self)
                self._zombie_threads = []
                self.preview_tab = mock.Mock()
                self.preview_button = mock.Mock()
                self.image_scroll_area = mock.Mock()

        window = Window()
        gate = threading.Event()
        skipped = mock.Mock(return_value='skipped')
        try:
            for name in ('first', 'second'):
                window._start_content_preview(name, 'text', lambda: gate.wait(5))
            window._start_content_preview('third', 'text', skipped)
            window._start_content_preview('last', 'text', lambda: 'latest')
            self.assertEqual(len(window._zombie_threads), 2)
            self.assertIsNone(window._content_preview_thread)
            gate.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                self.app.processEvents()
                if window.preview_tab.setPlainText.call_args == mock.call('latest'):
                    break
                time.sleep(0.005)
            skipped.assert_not_called()
            window.preview_tab.setPlainText.assert_called_with('latest')
        finally:
            gate.set()
            window._queued_content_preview = None
            for worker in window.findChildren(main.PreviewReadThread):
                worker.wait(5000)
            window.deleteLater()

    def test_close_waits_for_busy_text_preview(self):
        class Window(main.MainWindow):
            def __init__(self):
                main.QMainWindow.__init__(self)
                self._zombie_threads = []
                self._closing_pending = False
                self.preview_tab = mock.Mock()
                self.preview_button = mock.Mock()
                self.image_scroll_area = mock.Mock()
                self._close_largest_files_progress = mock.Mock()

        window = Window()
        gate = threading.Event()
        started = threading.Event()

        def slow_reader(path):
            started.set()
            gate.wait(5)
            return 'obsolete'

        window._read_text_preview = slow_reader
        window._preview_text('busy.txt')
        worker = window._content_preview_thread
        try:
            self.assertTrue(started.wait(2))
            with mock.patch.object(main.QTimer, 'singleShot') as retry:
                self.assertFalse(window.close())
                retry.assert_called_once()
            self.assertTrue(worker.isInterruptionRequested())
            self.assertIn(worker, window._zombie_threads)
            self.assertIsNone(window._content_preview_thread)
        finally:
            gate.set()
            worker.wait(5000)
            self.app.processEvents()
            window.deleteLater()

    def test_rapid_switches_keep_at_most_two_running_and_one_waiting(self):
        class Window(main.MainWindow):
            def __init__(self):
                main.QMainWindow.__init__(self)
                self._zombie_threads = []
                self.preview_tab = mock.Mock()
                self.preview_button = mock.Mock()
                self.image_scroll_area = mock.Mock()

        window = Window()
        gate = threading.Event()
        started = []
        called = []

        def blocking_reader(name):
            def reader():
                called.append(name)
                started.append(name)
                gate.wait(5)
                return name
            return reader

        def latest_reader(name):
            def reader():
                called.append(name)
                return 'content-' + name
            return reader

        try:
            for index in range(50):
                name = 'file%02d' % index
                reader = blocking_reader(name) if index < 2 else latest_reader(name)
                window._start_content_preview(name, 'text', reader)
                self.assertLessEqual(len(main._running_preview_threads(window)), 2)
            deadline = time.monotonic() + 2
            while len(started) < 2 and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertEqual(set(called), {'file00', 'file01'})
            generation, request = window._queued_content_preview
            self.assertEqual(request['path'], 'file49')
            self.assertEqual(len(main._running_preview_threads(window)), 2)
            gate.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                self.app.processEvents()
                if window.preview_tab.setPlainText.call_args == mock.call('content-file49'):
                    break
                time.sleep(0.005)
            self.assertEqual(sorted(called), ['file00', 'file01', 'file49'])
            window.preview_tab.setPlainText.assert_called_with('content-file49')
        finally:
            gate.set()
            for worker in window.findChildren(main.PreviewReadThread):
                worker.wait(5000)
            self.app.processEvents()
            window.deleteLater()

    def test_same_path_result_from_old_generation_is_rejected(self):
        class Window(main.MainWindow):
            def __init__(self):
                main.QMainWindow.__init__(self)
                self._zombie_threads = []
                self.preview_tab = mock.Mock()
                self.preview_button = mock.Mock()
                self.image_scroll_area = mock.Mock()

        window = Window()
        gate = threading.Event()
        started = threading.Event()

        def old_reader():
            started.set()
            gate.wait(5)
            return 'old-A'

        def wait_for(text):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                self.app.processEvents()
                if window.preview_tab.setPlainText.call_args == mock.call(text):
                    return True
                time.sleep(0.005)
            return False

        try:
            window._start_content_preview('A.txt', 'text', old_reader)
            self.assertTrue(started.wait(2))
            window._start_content_preview('B.txt', 'text', lambda: 'B')
            self.assertTrue(wait_for('B'))
            window._start_content_preview('A.txt', 'text', lambda: 'new-A')
            self.assertTrue(wait_for('new-A'))
            gate.set()
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertEqual(
                window.preview_tab.setPlainText.call_args, mock.call('new-A')
            )
        finally:
            gate.set()
            for worker in window.findChildren(main.PreviewReadThread):
                worker.wait(5000)
            self.app.processEvents()
            window.deleteLater()

    def test_archive_and_video_previews_count_toward_global_limit(self):
        class Window(main.MainWindow):
            def __init__(self):
                main.QMainWindow.__init__(self)
                self._zombie_threads = []
                self.preview_tab = mock.Mock()
                self.preview_button = mock.Mock()
                self.image_scroll_area = mock.Mock()

        for attr_name, preview_call in (
            (
                'ArchivePreviewThread',
                lambda window: window._preview_archive('blocked.zip', '.zip'),
            ),
            (
                'VideoFrameThread',
                lambda window: window._preview_video('blocked.mp4'),
            ),
        ):
            window = Window()
            gate = threading.Event()
            content_started = threading.Event()
            other_started = threading.Event()
            base_class = getattr(main, attr_name)

            class BlockingThread(base_class):
                def run(self):
                    other_started.set()
                    gate.wait(5)

            try:
                window._start_content_preview(
                    'a.txt', 'text',
                    lambda: (content_started.set(), gate.wait(5), 'a')[2],
                )
                self.assertTrue(content_started.wait(2))
                with mock.patch.object(main, attr_name, BlockingThread):
                    preview_call(window)
                self.assertTrue(other_started.wait(2))
                running = main._running_preview_threads(window)
                self.assertEqual(len(running), 2, attr_name)
                skipped = mock.Mock(return_value='skipped')
                window._start_content_preview('c.txt', 'text', skipped)
                self.assertIsNotNone(window._queued_content_preview, attr_name)
                skipped.assert_not_called()
            finally:
                gate.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    self.app.processEvents()
                    workers = window.findChildren(main.QThread)
                    for worker in workers:
                        if worker.isRunning():
                            worker.wait(100)
                    if (
                        not any(worker.isRunning() for worker in workers)
                        and not window._zombie_threads
                        and not getattr(window, '_queued_content_preview', None)
                    ):
                        break
                    time.sleep(0.005)
                for worker in window.findChildren(main.QThread):
                    worker.wait(5000)
                self.app.processEvents()
                window.deleteLater()
                self.app.processEvents()

    def test_disabling_preview_invalidates_running_worker(self):
        class Window(main.MainWindow):
            def __init__(self):
                main.QMainWindow.__init__(self)
                self._zombie_threads = []
                self.preview_tab = mock.Mock()
                self.preview_button = mock.Mock()
                self.image_scroll_area = mock.Mock()

        window = Window()
        gate = threading.Event()
        started = threading.Event()

        def slow_reader():
            started.set()
            gate.wait(5)
            return 'obsolete'

        try:
            window._start_content_preview('a.txt', 'text', slow_reader)
            self.assertTrue(started.wait(2))
            worker = window._content_preview_thread
            window.preview_text_enabled = False
            with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
                path = os.path.join(root, 'a.txt')
                with open(path, 'w', encoding='utf-8') as stream:
                    stream.write('content')
                window.preview_file(path)
            self.assertTrue(worker.isInterruptionRequested())
            self.assertIn(worker, window._zombie_threads)
            self.assertIsNone(window._content_preview_thread)
            gate.set()
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertNotIn(
                mock.call('obsolete'),
                window.preview_tab.setPlainText.call_args_list,
            )
        finally:
            gate.set()
            for child in window.findChildren(main.PreviewReadThread):
                child.wait(5000)
            self.app.processEvents()
            window.deleteLater()

    def test_close_timeout_can_cancel_pending_update(self):
        window = SimpleNamespace(_close_retry_count=30, _pending_update_command=['update'], close=mock.Mock())
        with mock.patch.object(main.QMessageBox, 'question', return_value=main.QMessageBox.No):
            main.MainWindow._retry_close(window)
        self.assertIsNone(window._pending_update_command)
        window.close.assert_not_called()

    def test_delayed_disabled_preview_preserves_button_target(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'preview.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('preview content')

            do_preview = mock.Mock()
            window = SimpleNamespace(
                _scheduled_preview_path=path,
                _manual_preview_path=None,
                preview_text_enabled=False,
                preview_button=mock.Mock(),
                preview_tab=mock.Mock(),
                image_scroll_area=mock.Mock(),
                isVisible=lambda: True,
                _do_preview=do_preview,
            )
            window._preview_category = lambda ext: main.MainWindow._preview_category(window, ext)
            window._show_preview_button = (
                lambda file_path, type_name: main.MainWindow._show_preview_button(
                    window,
                    file_path,
                    type_name,
                )
            )
            window.preview_file = lambda file_path: main.MainWindow.preview_file(window, file_path)

            main.MainWindow._execute_pending_preview(window)

            self.assertIsNone(window._scheduled_preview_path)
            self.assertEqual(window._manual_preview_path, path)
            window.preview_button.show.assert_called_once()

            main.MainWindow._on_preview_button_clicked(window)

            self.assertIsNone(window._manual_preview_path)
            do_preview.assert_called_once_with(path)

    def test_cancel_pending_preview_stops_owned_timer(self):
        timer = mock.Mock()
        timer.isActive.return_value = True
        window = SimpleNamespace(
            _preview_timer=timer,
            _scheduled_preview_path='old-file.txt',
        )

        main.MainWindow._cancel_pending_preview(window)

        timer.stop.assert_called_once()
        self.assertIsNone(window._scheduled_preview_path)

    def test_real_qtimer_and_button_click_load_preview(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'preview.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('preview content')

            parent = main.QWidget()
            button = main.QPushButton(parent)
            preview_tab = main.QTextEdit(parent)
            image_area = main.QWidget(parent)
            loaded = []
            timer = main.QTimer(parent)
            timer.setSingleShot(True)
            timer.setInterval(1)
            window = SimpleNamespace(
                _scheduled_preview_path=path,
                _manual_preview_path=None,
                _preview_timer=timer,
                preview_text_enabled=False,
                preview_button=button,
                preview_tab=preview_tab,
                image_scroll_area=image_area,
                isVisible=lambda: True,
                _do_preview=loaded.append,
            )
            window._preview_category = lambda ext: main.MainWindow._preview_category(window, ext)
            window._show_preview_button = (
                lambda file_path, type_name: main.MainWindow._show_preview_button(
                    window,
                    file_path,
                    type_name,
                )
            )
            window.preview_file = lambda file_path: main.MainWindow.preview_file(window, file_path)
            window._execute_pending_preview = (
                lambda: main.MainWindow._execute_pending_preview(window)
            )
            window._on_preview_button_clicked = (
                lambda: main.MainWindow._on_preview_button_clicked(window)
            )
            timer.timeout.connect(window._execute_pending_preview)
            button.clicked.connect(window._on_preview_button_clicked)

            timer.start()
            deadline = time.monotonic() + 1
            while timer.isActive() and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)

            self.assertFalse(timer.isActive())
            self.assertEqual(window._manual_preview_path, path)
            button.click()
            self.app.processEvents()
            self.assertEqual(loaded, [path])
            self.assertIsNone(window._manual_preview_path)
            parent.deleteLater()


class UpdateDownloadSafetyTests(unittest.TestCase):
    def test_confirmation_uses_final_exe_path_and_can_decline(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'update')
            with open(path + '.exe', 'wb') as stream:
                stream.write(b'original')
            with mock.patch.object(main.QFileDialog, 'getSaveFileName', return_value=(path, '')), \
                    mock.patch.object(main.QMessageBox, 'question', return_value=main.QMessageBox.No) as ask:
                self.assertIsNone(main.MainWindow._choose_update_destination(mock.Mock(), path))
                self.assertIn(path + '.exe', ask.call_args.args[2])
                ask.return_value = main.QMessageBox.Yes
                dest, snapshot = main.MainWindow._choose_update_destination(mock.Mock(), path)
            self.assertEqual(dest, path + '.exe')
            self.assertEqual(snapshot, main._created_snapshot(dest))

    def test_download_does_not_overwrite_new_or_changed_file(self):
        for existed in (False, True):
            with self.subTest(existed=existed), tempfile.TemporaryDirectory() as root:
                path = os.path.join(root, 'update.exe')
                if existed:
                    with open(path, 'wb') as stream:
                        stream.write(b'old')
                thread = main.UpdateDownloadThread('https://example.invalid', path,
                                                   destination_snapshot=main._created_snapshot(path))
                with open(thread.part_path, 'wb') as stream:
                    stream.write(b'download')
                with open(path, 'wb') as stream:
                    stream.write(b'changed')
                with self.assertRaises(OSError):
                    thread._commit_download()
                self.assertEqual(read_text(path), 'changed')

    def test_invalid_resume_restarts_as_full_download(self):
        for status in (206, 416):
            with self.subTest(status=status), tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
                save_path = os.path.join(root, 'update.exe')
                thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
                with open(thread.part_path, 'wb') as stream:
                    stream.write(b'old')
                stale = mock.MagicMock()
                stale.getcode.return_value = 206
                stale.headers = {'Content-Range': 'bytes 2-4/5'}
                if status == 416:
                    stale = urllib.error.HTTPError(thread.url, 416, 'range unavailable', None, None)
                full = mock.MagicMock()
                full.getcode.return_value = 200
                full.headers = {'Content-Length': '5'}
                full.read.side_effect = [b'fresh', b'']
                with mock.patch.object(main, '_urlopen_with_proxy', side_effect=[stale, full]) as request:
                    self.assertTrue(thread._download_once(1))
                self.assertEqual(read_text(save_path), 'fresh')
                self.assertEqual(request.call_args_list[0].args[0].get_header('Range'), 'bytes=3-')
                self.assertIsNone(request.call_args_list[1].args[0].get_header('Range'))

    def test_valid_resume_uses_total_from_content_range(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            with open(thread.part_path, 'wb') as stream:
                stream.write(b'hel')
            response = mock.MagicMock()
            response.getcode.return_value = 206
            response.headers = {'Content-Range': 'bytes 3-4/5'}
            response.read.side_effect = [b'lo', b'']
            with mock.patch.object(main, '_urlopen_with_proxy', return_value=response):
                self.assertTrue(thread._download_once(1))
            self.assertEqual(read_text(save_path), 'hello')

    def test_wrong_size_is_rejected_before_replacing_destination(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            with open(save_path, 'wb') as stream:
                stream.write(b'previous')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path, expected_size=3)
            response = mock.MagicMock()
            response.getcode.return_value = 200
            response.headers = {'Content-Length': '5'}
            response.read.side_effect = [b'fresh', b'']
            with mock.patch.object(main, '_urlopen_with_proxy', return_value=response):
                with self.assertRaises(main.UpdateDownloadIntegrityError):
                    thread._download_once(1)
            self.assertEqual(read_text(save_path), 'previous')

    def test_terminal_failure_preserves_partial_for_resume(self):
        """网络类失败保留 .part 供下次续传（与取消路径语义一致）；失败消息含续传提示。"""
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            thread.MAX_RETRIES = 0
            with open(thread.part_path, 'wb') as stream:
                stream.write(b'partial')
            failures = []
            thread.download_failed.connect(failures.append)
            error = urllib.error.HTTPError(thread.url, 404, 'not found', None, None)
            with mock.patch.object(thread, '_download_once', side_effect=error):
                thread.run()

            self.assertTrue(os.path.exists(thread.part_path))
            self.assertIn('GitHub 返回错误：HTTP 404', failures[0])
            self.assertIn('自动续传', failures[0])

    def test_integrity_failure_removes_partial_file(self):
        """内容校验失败清理临时文件（内容错误续传无意义）。"""
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            thread.MAX_RETRIES = 0
            with open(thread.part_path, 'wb') as stream:
                stream.write(b'partial')
            failures = []
            thread.download_failed.connect(failures.append)
            with mock.patch.object(thread, '_download_once', side_effect=main.UpdateDownloadIntegrityError('bad digest')):
                thread.run()

            self.assertFalse(os.path.exists(thread.part_path))
            self.assertIn('bad digest', failures[0])

    def test_partial_file_survives_between_automatic_retries(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            thread.MAX_RETRIES = 1
            with open(thread.part_path, 'wb') as stream:
                stream.write(b'partial')
            observed = []

            def download_attempt(attempt):
                observed.append((attempt, os.path.exists(thread.part_path)))
                if attempt == 1:
                    raise urllib.error.URLError('temporary outage')
                os.replace(thread.part_path, thread.save_path)
                return True

            with mock.patch.object(thread, '_download_once', side_effect=download_attempt):
                with mock.patch.object(thread, '_sleep_with_cancel', return_value=True):
                    thread.run()

            self.assertEqual(observed, [(1, True), (2, True)])
            self.assertTrue(os.path.exists(save_path))
            self.assertFalse(os.path.exists(thread.part_path))

    def test_cancellation_preserves_partial_file(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            with open(thread.part_path, 'wb') as stream:
                stream.write(b'partial')
            canceled = []
            thread.download_canceled.connect(lambda path, size: canceled.append((path, size)))
            with mock.patch.object(thread, 'isInterruptionRequested', return_value=True):
                thread.run()

            self.assertTrue(os.path.exists(thread.part_path))
            self.assertEqual(canceled, [(thread.part_path, 7)])

    def test_cleanup_failure_is_reported(self):
        """内容校验失败路径：_reset_partial 清理异常必须被报告（网络类失败保留 .part 不清理）。"""
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            thread.MAX_RETRIES = 0
            failures = []
            thread.download_failed.connect(failures.append)
            with mock.patch.object(thread, '_download_once', side_effect=main.UpdateDownloadIntegrityError('bad data')):
                with mock.patch.object(
                    thread,
                    '_reset_partial',
                    return_value=PermissionError(13, 'access denied'),
                ):
                    thread.run()

            self.assertEqual(len(failures), 1)
            self.assertIn('下载临时文件未能清理', failures[0])
            self.assertIn(thread.part_path, failures[0])

    def test_cancel_during_integrity_check_keeps_partial(self):
        """下载完成后的 SHA-256 校验阶段被取消：走 canceled 路径且保留 .part（不误报校验失败）。"""
        class FakeResponse(object):
            status = 200
            headers = {'Content-Length': '5'}
            def __init__(self, data):
                self._data = data
                self._pos = 0
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def getcode(self):
                return 200
            def read(self, n):
                if self._pos >= len(self._data):
                    return b''
                chunk = self._data[self._pos:self._pos + n]
                self._pos += len(chunk)
                return chunk

        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path, expected_size=5, expected_sha256='0' * 64)
            canceled = []
            failed = []
            thread.download_canceled.connect(lambda p, s: canceled.append((p, s)))
            thread.download_failed.connect(lambda m: failed.append(m))
            counter = [0]
            def interrupt_late():
                # 前几次检查（下载循环/哈希计算）返回 False，校验完成后返回 True
                counter[0] += 1
                return counter[0] >= 4
            with mock.patch.object(thread, 'isInterruptionRequested', side_effect=interrupt_late):
                with mock.patch.object(main, '_urlopen_with_proxy', return_value=FakeResponse(b'hello')):
                    result = thread._download_once(1)

            self.assertFalse(result)
            self.assertEqual(len(canceled), 1)
            self.assertTrue(os.path.exists(thread.part_path))
            self.assertEqual(len(failed), 0)

    def test_old_and_new_downloads_never_share_part_or_delete_each_other(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            old = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            new = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            try:
                old._claim_part_path()
                old_part = old.part_path
                with open(old_part, 'wb') as stream:
                    stream.write(b'old-partial')
                new._claim_part_path()
                self.assertNotEqual(new.part_path, old_part)
                with open(new.part_path, 'wb') as stream:
                    stream.write(b'new-partial')
                # 旧任务清理自己未完成的 .part 时不能删除新任务的 .part
                self.assertIsNone(old._reset_partial())
                self.assertFalse(os.path.exists(old_part))
                self.assertTrue(os.path.exists(new.part_path))
                self.assertEqual(read_text(new.part_path), 'new-partial')
            finally:
                old._release_part_claim()
                new._release_part_claim()

    def test_stale_part_lock_is_reclaimed_for_resume(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            child = subprocess.Popen([sys.executable, '-c', 'pass'])
            child.wait()
            with open(thread.part_path + '.lock', 'w', encoding='ascii') as stream:
                stream.write('%d dead' % child.pid)
            thread._claim_part_path()
            try:
                self.assertEqual(
                    thread.part_path,
                    save_path + '.' + thread._url_fingerprint + '.part',
                )
                self.assertIsNotNone(thread._part_lock_token)
            finally:
                thread._release_part_claim()

    def test_lock_owner_alive_uses_process_state(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            thread = main.UpdateDownloadThread(
                'https://example.invalid/update.exe',
                os.path.join(root, 'update.exe'),
            )
            lock_path = os.path.join(root, 'owner.lock')
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])
            try:
                with open(lock_path, 'w', encoding='ascii') as stream:
                    stream.write('%d token' % child.pid)
                self.assertTrue(thread._lock_owner_alive(lock_path))
            finally:
                child.terminate()
                child.wait()
            with open(lock_path, 'w', encoding='ascii') as stream:
                stream.write('%d token' % child.pid)
            self.assertFalse(thread._lock_owner_alive(lock_path))

    def test_random_orphan_part_is_found_on_next_claim(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            holder = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            orphan = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            finder = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            try:
                holder._claim_part_path()
                orphan._claim_part_path()
                self.assertNotEqual(orphan.part_path, holder.part_path)
                with open(orphan.part_path, 'wb') as stream:
                    stream.write(b'partial')
                orphan._release_part_claim()
                finder._claim_part_path()
                self.assertEqual(finder.part_path, orphan.part_path)
            finally:
                holder._release_part_claim()
                finder._release_part_claim()

    def test_random_orphan_is_adopted_after_all_tasks_exit_and_resumed(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            holder = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            orphan = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            finder = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            try:
                holder._claim_part_path()
                orphan._claim_part_path()
                orphan_part = orphan.part_path
                with open(orphan_part, 'wb') as stream:
                    stream.write(b'hel')
                orphan._release_part_claim()
                holder._release_part_claim()
                self.assertFalse(os.path.exists(holder._default_part_path))
                finder._claim_part_path()
                self.assertEqual(finder.part_path, orphan_part)
                response = mock.MagicMock()
                response.getcode.return_value = 206
                response.headers = {'Content-Range': 'bytes 3-4/5'}
                response.read.side_effect = [b'lo', b'']
                with mock.patch.object(
                    main, '_urlopen_with_proxy', return_value=response
                ) as request:
                    self.assertTrue(finder._download_once(1))
                self.assertEqual(read_text(save_path), 'hello')
                self.assertEqual(
                    request.call_args.args[0].get_header('Range'), 'bytes=3-'
                )
            finally:
                holder._release_part_claim()
                finder._release_part_claim()

    def test_empty_default_part_does_not_hide_random_orphan(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            thread = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            default_part = thread._default_part_path
            with open(default_part, 'wb'):
                pass
            random_part = save_path + '.' + thread._url_fingerprint + '.abcdef.part'
            with open(random_part, 'wb') as stream:
                stream.write(b'partial')
            try:
                thread._claim_part_path()
                self.assertEqual(thread.part_path, random_part)
            finally:
                thread._release_part_claim()

    def test_locked_random_part_is_not_shared(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            save_path = os.path.join(root, 'update.exe')
            default_owner = main.UpdateDownloadThread(
                'https://example.invalid/update.exe', save_path
            )
            busy = main.UpdateDownloadThread('https://example.invalid/update.exe', save_path)
            finder = main.UpdateDownloadThread(
                'https://example.invalid/update.exe', save_path
            )
            try:
                default_owner._claim_part_path()
                busy._claim_part_path()
                with open(busy.part_path, 'wb') as stream:
                    stream.write(b'busy')
                finder._claim_part_path()
                self.assertNotEqual(finder.part_path, busy.part_path)
                self.assertTrue(os.path.exists(busy.part_path))
                self.assertEqual(read_text(busy.part_path), 'busy')
            finally:
                default_owner._release_part_claim()
                busy._release_part_claim()
                finder._release_part_claim()

    def test_missing_digest_blocks_automatic_install(self):
        sender = object()
        window = SimpleNamespace(
            _check_update_thread=sender,
            sender=lambda: sender,
            _safe_stop_thread=mock.Mock(),
            statusBar=mock.Mock(),
            _can_update_in_place=lambda: (True, ''),
            _ask_download_update=lambda message, can_update: 'update',
            _download_update_asset=mock.Mock(),
            _ask_apply_update=mock.Mock(),
            _open_url=mock.Mock(),
        )
        for name in ('_is_newer_version', '_parse_version_tuple', '_pick_release_exe_asset'):
            setattr(window, name, getattr(main.MainWindow, name).__get__(window))
        payload = {
            'tag_name': 'v9.9.9',
            'html_url': 'https://github.com/FengBujue0104/SeavoExplorer/releases/tag/v9.9.9',
            'assets': [{
                'name': 'SeavoExplorer.exe',
                'size': 123,
                'browser_download_url': 'https://github.com/example.exe',
                'digest': '',
            }],
        }
        with mock.patch.object(main.QMessageBox, 'warning') as warning:
            main.MainWindow._on_update_check_ready(window, payload)
        window._download_update_asset.assert_not_called()
        window._ask_apply_update.assert_not_called()
        self.assertIn('SHA-256', warning.call_args.args[2])


class TargetRootRaceTests(unittest.TestCase):
    def test_extraction_aborts_when_target_root_is_replaced_before_commit(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            working = os.path.join(root, 'work')
            os.mkdir(working)
            archive = os.path.join(working, 'payload.7z')
            with open(archive, 'wb') as stream:
                stream.write(b'A')
            moved = os.path.join(root, 'work-moved')
            original_validate = main._validate_staged_tree
            manifest = [{
                'name': 'doc.txt', 'size': 1, 'compressed_size': 1,
                'is_dir': False, 'encrypted': False,
                'is_link': False, 'is_special': False,
            }]

            def fake_extract(_sevenzip, _archive, stage_dir, _cancel, _callback):
                with open(os.path.join(stage_dir, 'doc.txt'), 'wb') as stream:
                    stream.write(b'A')

            def validate_then_replace(
                stage_dir, manifest, is_canceled, expected_stage_identity=None
            ):
                result = original_validate(
                    stage_dir, manifest, is_canceled, expected_stage_identity
                )
                os.rename(working, moved)
                os.mkdir(working)
                return result

            with mock.patch.object(main, '_inspect_7z_archive', return_value=manifest):
                with mock.patch.object(main, '_extract_7z_to_stage', side_effect=fake_extract):
                    with mock.patch.object(
                        main, '_validate_staged_tree', side_effect=validate_then_replace
                    ):
                        with self.assertRaises(main.ArchiveSafetyError) as context:
                            main._transactional_extract_archive(archive, sevenzip='fake7z')
            self.assertIn('目标目录已被替换', str(context.exception))
            self.assertEqual(os.listdir(working), [])
            self.assertTrue(os.path.exists(os.path.join(moved, 'payload.7z')))

    def test_file_paste_aborts_when_target_dir_is_replaced_before_commit(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            target = os.path.join(root, 'target')
            os.mkdir(target)
            source = os.path.join(root, 'source.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('payload')
            moved = os.path.join(root, 'target-moved')
            original_copy = main._copy_stable_content

            def copy_then_replace(path, destination, is_canceled, snapshot):
                original_copy(path, destination, is_canceled, snapshot)
                os.rename(target, moved)
                os.mkdir(target)

            with mock.patch.object(
                main, '_copy_stable_content', side_effect=copy_then_replace
            ):
                with self.assertRaises((OSError, main.ArchiveSafetyError)):
                    main.MainWindow._paste_single(SimpleNamespace(), source, target)
            self.assertEqual(os.listdir(target), [])
            self.assertEqual(read_text(source), 'payload')

    def test_directory_paste_aborts_when_target_dir_is_replaced_before_commit(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            target = os.path.join(root, 'target')
            os.mkdir(target)
            source = os.path.join(root, 'tree')
            os.mkdir(source)
            with open(os.path.join(source, 'f.txt'), 'w', encoding='utf-8') as stream:
                stream.write('payload')
            moved = os.path.join(root, 'target-moved')
            original_copytree = main.shutil.copytree

            def copytree_then_replace(*args, **kwargs):
                result = original_copytree(*args, **kwargs)
                os.rename(target, moved)
                os.mkdir(target)
                return result

            with mock.patch.object(
                main.shutil, 'copytree', side_effect=copytree_then_replace
            ):
                with self.assertRaises((OSError, main.ArchiveSafetyError)):
                    main.MainWindow._paste_single(SimpleNamespace(), source, target)
            self.assertEqual(os.listdir(target), [])
            self.assertEqual(read_text(os.path.join(source, 'f.txt')), 'payload')

    def test_directory_paste_keeps_committed_copy_when_cleanup_fails(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            target = os.path.join(root, 'target')
            os.mkdir(target)
            source = os.path.join(root, 'tree')
            os.mkdir(source)
            with open(os.path.join(source, 'f.txt'), 'w', encoding='utf-8') as stream:
                stream.write('payload')
            original_remove = main._remove_owned_tree

            def block_staging(path):
                if '.seavo-copy-' in path:
                    raise PermissionError('locked')
                return original_remove(path)

            stub = SimpleNamespace()
            with mock.patch.object(main, '_remove_owned_tree', side_effect=block_staging):
                destination = main.MainWindow._paste_single(stub, source, target)
            self.assertTrue(os.path.exists(os.path.join(destination, 'f.txt')))
            self.assertEqual(
                read_text(os.path.join(destination, 'f.txt')), 'payload'
            )
            self.assertIn('.seavo-copy-', stub._paste_cleanup_leftover)

    def test_old_archive_aborts_when_old_dir_is_replaced_before_commit(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'doc.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('payload')
            old_dir = os.path.join(root, 'old')
            moved_old = os.path.join(root, 'old-moved')
            original_lexists = os.path.lexists
            triggered = {'value': False}

            def lexists_then_replace(path):
                if not triggered['value'] and os.path.basename(path) == 'doc.txt':
                    triggered['value'] = True
                    os.rename(old_dir, moved_old)
                    os.mkdir(old_dir)
                return original_lexists(path)

            window = SimpleNamespace(
                _reset_preview=mock.Mock(),
                statusBar=mock.Mock(),
            )
            with mock.patch.object(main.os.path, 'lexists', side_effect=lexists_then_replace):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    main.MainWindow.archive_to_old_folder(window, [source])
            self.assertTrue(triggered['value'])
            self.assertTrue(os.path.exists(source))
            self.assertEqual(os.listdir(old_dir), [])
            self.assertEqual(warning.call_count, 1)
            self.assertIn('归档', warning.call_args.args[1])

    def test_paste_rejects_swapped_staging(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            target = os.path.join(root, 'target')
            os.mkdir(target)
            source = os.path.join(root, 'tree')
            os.mkdir(source)
            with open(os.path.join(source, 'one.txt'), 'w', encoding='utf-8') as stream:
                stream.write('one')
            original_copytree = main.shutil.copytree

            def copytree_then_swap(source_arg, staged, **kwargs):
                result = original_copytree(source_arg, staged, **kwargs)
                os.rename(staged, staged + '.orig')
                os.mkdir(staged)
                with open(os.path.join(staged, 'later.txt'), 'w', encoding='utf-8') as stream:
                    stream.write('later')
                return result

            with mock.patch.object(
                main.shutil, 'copytree', side_effect=copytree_then_swap
            ):
                with self.assertRaises(main.ArchiveSafetyError):
                    main.MainWindow._paste_single(SimpleNamespace(), source, target)
            self.assertFalse(os.path.exists(os.path.join(target, 'tree')))
            self.assertFalse(os.path.exists(os.path.join(target, 'tree_副本1')))
            staging_dirs = [
                name for name in os.listdir(target) if name.startswith('.seavo-copy-')
            ]
            self.assertEqual(len(staging_dirs), 1)
            replacement = os.path.join(target, staging_dirs[0], 'copy', 'later.txt')
            self.assertEqual(read_text(replacement), 'later')
            self.assertEqual(read_text(os.path.join(source, 'one.txt')), 'one')

    def test_paste_rejects_swapped_empty_staged_copy(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            target = os.path.join(root, 'target')
            os.mkdir(target)
            source = os.path.join(root, 'tree')
            os.mkdir(source)
            original_copytree = main.shutil.copytree

            def copytree_then_swap(source_arg, staged, **kwargs):
                result = original_copytree(source_arg, staged, **kwargs)
                os.rename(staged, staged + '.orig')
                os.mkdir(staged)
                return result

            with mock.patch.object(
                main.shutil, 'copytree', side_effect=copytree_then_swap
            ):
                with self.assertRaises(main.ArchiveSafetyError):
                    main.MainWindow._paste_single(SimpleNamespace(), source, target)
            self.assertFalse(os.path.exists(os.path.join(target, 'tree')))
            staging_dirs = [
                name for name in os.listdir(target) if name.startswith('.seavo-copy-')
            ]
            self.assertEqual(len(staging_dirs), 1)
            staging = os.path.join(target, staging_dirs[0])
            self.assertTrue(os.path.isdir(os.path.join(staging, 'copy')))
            self.assertTrue(os.path.isdir(os.path.join(staging, 'copy.orig')))

    def test_paste_rejects_replaced_outer_staging(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            target = os.path.join(root, 'target')
            os.mkdir(target)
            source = os.path.join(root, 'tree')
            os.mkdir(source)
            with open(os.path.join(source, 'one.txt'), 'w', encoding='utf-8') as stream:
                stream.write('one')
            original_copytree = main.shutil.copytree

            def copytree_then_replace_outer(source_arg, staged, **kwargs):
                result = original_copytree(source_arg, staged, **kwargs)
                staging_root = os.path.dirname(staged)
                os.rename(staging_root, staging_root + '.orig')
                os.mkdir(staging_root)
                return result

            with mock.patch.object(
                main.shutil, 'copytree', side_effect=copytree_then_replace_outer
            ):
                with self.assertRaises(main.ArchiveSafetyError):
                    main.MainWindow._paste_single(SimpleNamespace(), source, target)
            self.assertFalse(os.path.exists(os.path.join(target, 'tree')))
            names = os.listdir(target)
            self.assertTrue(any(name.endswith('.orig') for name in names))
            staging_dirs = [
                name for name in names
                if name.startswith('.seavo-copy-') and not name.endswith('.orig')
            ]
            self.assertEqual(len(staging_dirs), 1)
            self.assertEqual(os.listdir(os.path.join(target, staging_dirs[0])), [])
            backup = [name for name in names if name.endswith('.orig')][0]
            self.assertTrue(
                os.path.exists(os.path.join(target, backup, 'copy', 'one.txt'))
            )

    def test_paste_aborts_when_staged_replaced_during_name_conflict_retry(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            target = os.path.join(root, 'target')
            os.mkdir(target)
            existing = os.path.join(target, 'tree')
            os.mkdir(existing)
            with open(os.path.join(existing, 'keep.txt'), 'w', encoding='utf-8') as stream:
                stream.write('old')
            source = os.path.join(root, 'src', 'tree')
            os.makedirs(source)
            with open(os.path.join(source, 'one.txt'), 'w', encoding='utf-8') as stream:
                stream.write('one')
            original_lexists = os.path.lexists
            triggered = {'value': False}

            def lexists_then_replace(path):
                if not triggered['value'] and path == existing:
                    triggered['value'] = True
                    for name in os.listdir(target):
                        if name.startswith('.seavo-copy-'):
                            staged = os.path.join(target, name, 'copy')
                            os.rename(staged, staged + '.orig')
                            os.mkdir(staged)
                            with open(
                                os.path.join(staged, 'later.txt'), 'w', encoding='utf-8'
                            ) as stream:
                                stream.write('later')
                            break
                return original_lexists(path)

            with mock.patch.object(main.os.path, 'lexists', side_effect=lexists_then_replace):
                with self.assertRaises(main.ArchiveSafetyError):
                    main.MainWindow._paste_single(SimpleNamespace(), source, target)
            self.assertTrue(triggered['value'])
            self.assertEqual(read_text(os.path.join(existing, 'keep.txt')), 'old')
            self.assertFalse(os.path.exists(os.path.join(target, 'tree_副本1')))

    def test_extract_rejects_swapped_stage_single_and_multi(self):
        for entries in (('doc.txt',), ('a.txt', 'b.txt')):
            with self.subTest(entries=entries), tempfile.TemporaryDirectory(
                dir=TEST_TMP_ROOT
            ) as root:
                working = os.path.join(root, 'work')
                os.mkdir(working)
                archive = os.path.join(working, 'payload.zip')
                with zipfile.ZipFile(archive, 'w') as zf:
                    for entry in entries:
                        zf.writestr(entry, 'A')
                original_validate = main._validate_staged_tree

                def validate_then_swap(
                    stage_dir, manifest, is_canceled, expected_stage_identity=None
                ):
                    result = original_validate(
                        stage_dir, manifest, is_canceled, expected_stage_identity
                    )
                    os.rename(stage_dir, stage_dir + '.orig')
                    os.mkdir(stage_dir)
                    with open(
                        os.path.join(stage_dir, 'later.txt'), 'w', encoding='utf-8'
                    ) as stream:
                        stream.write('later')
                    return result

                with mock.patch.object(
                    main, '_validate_staged_tree', side_effect=validate_then_swap
                ):
                    with self.assertRaises(main.ArchiveSafetyError):
                        main._transactional_extract_archive(archive)
                names = os.listdir(working)
                self.assertNotIn('payload', names)
                self.assertIn('payload.zip', names)
                for entry in entries:
                    self.assertNotIn(entry, names)
                replacements = []
                for name in names:
                    if name.startswith('.seavo-extract-') and not name.endswith('.orig'):
                        candidate = os.path.join(working, name, 'later.txt')
                        if os.path.exists(candidate):
                            replacements.append(candidate)
                self.assertEqual(len(replacements), 1)
                self.assertEqual(read_text(replacements[0]), 'later')

    def test_commit_rejects_replaced_child(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            stage = os.path.join(root, 'stage')
            tree = os.path.join(stage, 'tree')
            os.makedirs(tree)
            child = os.path.join(tree, 'file.txt')
            with open(child, 'w', encoding='utf-8') as stream:
                stream.write('old')
            snapshot = main._collect_tree_snapshot(stage)
            stage_identity = main._directory_identity(stage)
            parent = os.path.join(root, 'parent')
            os.mkdir(parent)
            parent_identity = main._directory_identity(parent)
            os.rename(child, child + '.orig')
            with open(child, 'w', encoding='utf-8') as stream:
                stream.write('new')
            with mock.patch.object(main, '_rename_without_overwrite') as rename:
                with self.assertRaises(main.ArchiveSafetyError):
                    main._commit_staged_extraction(
                        stage, parent, 'payload',
                        stage_identity, parent_identity, snapshot,
                    )
            rename.assert_not_called()
            self.assertEqual(os.listdir(parent), [])
            self.assertEqual(read_text(child), 'new')
            self.assertEqual(read_text(child + '.orig'), 'old')

    def test_commit_rejects_swapped_stage_root(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            stage = os.path.join(root, 'stage')
            os.makedirs(os.path.join(stage, 'tree'))
            with open(
                os.path.join(stage, 'tree', 'file.txt'), 'w', encoding='utf-8'
            ) as stream:
                stream.write('old')
            snapshot = main._collect_tree_snapshot(stage)
            stage_identity = main._directory_identity(stage)
            parent = os.path.join(root, 'parent')
            os.mkdir(parent)
            parent_identity = main._directory_identity(parent)
            os.rename(stage, stage + '.orig')
            os.makedirs(os.path.join(stage, 'tree'))
            with open(
                os.path.join(stage, 'tree', 'file.txt'), 'w', encoding='utf-8'
            ) as stream:
                stream.write('new')
            with mock.patch.object(main, '_rename_without_overwrite') as rename:
                with self.assertRaises(main.ArchiveSafetyError):
                    main._commit_staged_extraction(
                        stage, parent, 'payload',
                        stage_identity, parent_identity, snapshot,
                    )
            rename.assert_not_called()
            self.assertEqual(os.listdir(parent), [])
            self.assertEqual(
                read_text(os.path.join(stage, 'tree', 'file.txt')), 'new'
            )


class ArchiveSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT)
        self.root = self.temp_dir.name

    def tearDown(self):
        self.temp_dir.cleanup()

    def assert_no_staging(self):
        leftovers = [
            name for name in os.listdir(self.root)
            if name.startswith(('.seavo-extract-', '.seavo-archive-copy-'))
        ]
        self.assertEqual(leftovers, [])

    def test_cleanup_refuses_wrong_or_missing_directory_identity(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            directory = tempfile.mkdtemp(dir=root)
            marker = os.path.join(directory, 'keep.txt')
            with open(marker, 'w', encoding='utf-8') as stream:
                stream.write('keep')
            result = main._cleanup_owned_tree(directory, ('wrong', 'id'))
            self.assertEqual(result.leftover, directory)
            self.assertTrue(result.replaced)
            self.assertTrue(os.path.exists(marker))
            result = main._cleanup_owned_tree(directory, None)
            self.assertEqual(result.leftover, directory)
            self.assertTrue(result.replaced)
            self.assertTrue(os.path.exists(marker))
            result = main._cleanup_owned_tree(
                directory, main._directory_identity(directory)
            )
            self.assertIsNone(result.leftover)
            self.assertFalse(result.replaced)
            self.assertFalse(os.path.exists(directory))

    def test_cleanup_stops_after_root_replacement(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            directory = tempfile.mkdtemp(dir=root)
            original_marker = os.path.join(directory, 'old.txt')
            with open(original_marker, 'w', encoding='utf-8') as stream:
                stream.write('old')
            identity = main._directory_identity(directory)
            moved = os.path.join(root, 'moved')
            calls = {'remove': 0, 'writable': 0, 'after_replace': 0}
            replaced = {'value': False}
            original_remove = main._remove_owned_tree

            def remove_then_replace(path):
                calls['remove'] += 1
                if not replaced['value']:
                    replaced['value'] = True
                    os.rename(directory, moved)
                    os.mkdir(directory)
                    marker = os.path.join(directory, 'new.txt')
                    with open(marker, 'w', encoding='utf-8') as stream:
                        stream.write('new')
                    os.chmod(marker, stat.S_IREAD)
                    raise PermissionError('replaced')
                calls['after_replace'] += 1
                return original_remove(path)

            def track_writable(path):
                calls['writable'] += 1
                if replaced['value']:
                    calls['after_replace'] += 1

            with mock.patch.object(main, '_remove_owned_tree', side_effect=remove_then_replace):
                with mock.patch.object(main, '_make_owned_tree_writable', side_effect=track_writable):
                    result = main._cleanup_owned_tree(directory, identity)
            self.assertEqual(result.leftover, directory)
            self.assertTrue(result.replaced)
            self.assertEqual(calls['after_replace'], 0)
            self.assertEqual(calls['writable'], 0)
            marker = os.path.join(directory, 'new.txt')
            self.assertTrue(os.path.exists(marker))
            self.assertEqual(read_text(marker), 'new')
            self.assertTrue(os.stat(marker).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
            self.assertEqual(read_text(original_marker.replace(directory, moved)), 'old')

    def test_cleanup_stops_when_root_replaced_during_wait(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            directory = tempfile.mkdtemp(dir=root)
            identity = main._directory_identity(directory)
            moved = os.path.join(root, 'moved')
            calls = {'remove': 0, 'writable': 0, 'after_replace': 0}
            replaced = {'value': False}

            def remove_once(path):
                calls['remove'] += 1
                if calls['remove'] > 1:
                    calls['after_replace'] += 1
                raise PermissionError('busy')

            def writable(path):
                calls['writable'] += 1

            def replace_during_sleep(_seconds):
                replaced['value'] = True
                os.rename(directory, moved)
                os.mkdir(directory)
                with open(os.path.join(directory, 'new.txt'), 'w', encoding='utf-8') as stream:
                    stream.write('new')

            with mock.patch.object(main, '_remove_owned_tree', side_effect=remove_once):
                with mock.patch.object(main, '_make_owned_tree_writable', side_effect=writable):
                    with mock.patch.object(main.time, 'sleep', side_effect=replace_during_sleep):
                        result = main._cleanup_owned_tree(directory, identity)
            self.assertTrue(replaced['value'])
            self.assertEqual(result.leftover, directory)
            self.assertTrue(result.replaced)
            self.assertEqual(calls['after_replace'], 0)
            self.assertEqual(calls['writable'], 1)
            self.assertTrue(os.path.exists(os.path.join(directory, 'new.txt')))

    def test_private_copy_cancel_reports_cleanup_failure(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'sample.7z')
            with open(source, 'wb') as stream:
                stream.write(b'A')
            original_remove = main._remove_owned_tree

            def block_copy(path):
                if '.seavo-archive-copy-' in path:
                    raise PermissionError('locked')
                return original_remove(path)

            with mock.patch.object(
                main, '_copy_stable_content',
                side_effect=main.ArchiveExtractionCanceled('复制被取消'),
            ):
                with mock.patch.object(main, '_remove_owned_tree', side_effect=block_copy):
                    with self.assertRaises(main.ArchiveExtractionCanceled) as context:
                        main._make_private_archive_copy(source, lambda: False)
            message = str(context.exception)
            self.assertIn('复制被取消', message)
            self.assertIn('.seavo-archive-copy-', message)
            self.assertIn('未能自动清理', message)

    def test_stage_cancel_reports_cleanup_failure(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            archive = os.path.join(root, 'payload.zip')
            with zipfile.ZipFile(archive, 'w') as zf:
                zf.writestr('doc.txt', 'payload')
            original_remove = main._remove_owned_tree

            def block_stage(path):
                if '.seavo-extract-' in path:
                    raise PermissionError('locked')
                return original_remove(path)

            with mock.patch.object(
                main, '_extract_zip_to_stage',
                side_effect=main.ArchiveExtractionCanceled('写入被取消'),
            ):
                with mock.patch.object(main, '_remove_owned_tree', side_effect=block_stage):
                    with self.assertRaises(main.ArchiveExtractionCanceled) as context:
                        main._transactional_extract_archive(archive)
            message = str(context.exception)
            self.assertIn('写入被取消', message)
            self.assertIn('.seavo-extract-', message)
            self.assertIn('未能自动清理', message)

    def test_progress_callback_error_after_copy_cleans_copy_directory(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'sample.7z')
            with open(source, 'wb') as stream:
                stream.write(b'A')
            calls = {'count': 0}

            def progress(text):
                calls['count'] += 1
                if calls['count'] == 2:
                    raise RuntimeError('callback failed')

            with self.assertRaises(RuntimeError):
                main._transactional_extract_archive(
                    source, sevenzip='fake7z', progress_callback=progress
                )
            self.assert_no_staging()

    def test_multivolume_rar_detection_is_case_insensitive_and_fails_closed(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            first = os.path.join(root, 'Sample.PART1.RAR')
            with open(first, 'wb') as stream:
                stream.write(b'A')
            second = os.path.join(root, 'sample.part2.rar')
            with open(second, 'wb') as stream:
                stream.write(b'B')
            self.assertTrue(main._is_multivolume_archive(first))
            with mock.patch.object(
                main.os, 'listdir', side_effect=PermissionError('denied')
            ):
                with self.assertRaises(main.ArchiveSafetyError):
                    main._is_multivolume_archive(first)

    def _fake_7z_manifest(self, name='doc.txt', size=1):
        return [{
            'name': name,
            'size': size,
            'compressed_size': size,
            'is_dir': False,
            'encrypted': False,
            'is_link': False,
            'is_special': False,
        }]

    def test_existing_single_file_is_renamed_not_overwritten(self):
        existing = os.path.join(self.root, 'doc.txt')
        with open(existing, 'w', encoding='utf-8') as stream:
            stream.write('old')
        archive = os.path.join(self.root, 'sample.zip')
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('doc.txt', 'new')

        destination = main._transactional_extract_archive(archive)

        self.assertEqual(os.path.basename(destination), 'doc (1).txt')
        self.assertEqual(read_text(existing), 'old')
        self.assertEqual(read_text(destination), 'new')
        with zipfile.ZipFile(archive) as zf:
            self.assertIsNone(zf.testzip())
        self.assert_no_staging()

    def test_multiple_top_level_items_use_unique_directory(self):
        existing_dir = os.path.join(self.root, 'bundle')
        os.mkdir(existing_dir)
        with open(os.path.join(existing_dir, 'keep.txt'), 'w', encoding='utf-8') as stream:
            stream.write('keep')
        archive = os.path.join(self.root, 'bundle.zip')
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('a.txt', 'a')
            zf.writestr('dir/b.txt', 'b')

        destination = main._transactional_extract_archive(archive)

        self.assertEqual(os.path.basename(destination), 'bundle (1)')
        self.assertEqual(read_text(os.path.join(existing_dir, 'keep.txt')), 'keep')
        self.assertEqual(read_text(os.path.join(destination, 'a.txt')), 'a')
        self.assertEqual(read_text(os.path.join(destination, 'dir', 'b.txt')), 'b')
        self.assert_no_staging()

    def test_archive_cannot_overwrite_itself(self):
        archive = os.path.join(self.root, 'self.zip')
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('self.zip', 'payload')

        destination = main._transactional_extract_archive(archive)

        self.assertEqual(os.path.basename(destination), 'self (1).zip')
        with zipfile.ZipFile(archive) as zf:
            self.assertIsNone(zf.testzip())
        self.assertEqual(read_text(destination), 'payload')
        self.assert_no_staging()

    def test_traversal_and_case_collisions_are_rejected(self):
        traversal = os.path.join(self.root, 'traversal.zip')
        with zipfile.ZipFile(traversal, 'w') as zf:
            zf.writestr('../escape.txt', 'bad')
        with self.assertRaises(main.ArchiveSafetyError):
            main._transactional_extract_archive(traversal)

        collision = os.path.join(self.root, 'collision.zip')
        with zipfile.ZipFile(collision, 'w') as zf:
            zf.writestr('A.txt', 'a')
            zf.writestr('a.txt', 'b')
        with self.assertRaises(main.ArchiveSafetyError):
            main._transactional_extract_archive(collision)
        self.assert_no_staging()

    def test_zip_symlink_is_rejected(self):
        archive = os.path.join(self.root, 'link.zip')
        info = zipfile.ZipInfo('link')
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr(info, 'target.txt')
        with self.assertRaises(main.ArchiveSafetyError):
            main._transactional_extract_archive(archive)
        self.assert_no_staging()

    def test_cancel_after_validation_does_not_commit(self):
        archive = os.path.join(self.root, 'cancel.zip')
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('payload.txt', 'payload')
        canceled = {'value': False}
        original_validate = main._validate_staged_tree

        def validate_then_cancel(
            stage_dir, manifest, is_canceled, expected_stage_identity=None
        ):
            result = original_validate(
                stage_dir, manifest, is_canceled, expected_stage_identity
            )
            canceled['value'] = True
            return result

        with mock.patch.object(main, '_validate_staged_tree', side_effect=validate_then_cancel):
            with self.assertRaises(main.ArchiveExtractionCanceled):
                main._transactional_extract_archive(
                    archive,
                    is_canceled=lambda: canceled['value'],
                )
        self.assertFalse(os.path.exists(os.path.join(self.root, 'payload.txt')))
        self.assert_no_staging()

    def test_cancel_signal_carries_cleanup_leftover_message(self):
        thread = main.ArchiveExtractThread('payload.zip', None, None)
        messages = []
        thread.extract_canceled.connect(messages.append)
        with mock.patch.object(
            main,
            '_transactional_extract_archive',
            side_effect=main.ArchiveExtractionCanceled('残留临时目录 C:/tmp/x'),
        ):
            thread.run()
        self.assertEqual(messages, ['残留临时目录 C:/tmp/x'])

    def test_7z_extract_uses_private_copy_after_source_replacement(self):
        source = os.path.join(self.root, 'sample.7z')
        with open(source, 'wb') as stream:
            stream.write(b'A')
        seen = {}

        def fake_inspect(_sevenzip, archive_path, _is_canceled, _process_callback):
            seen['inspect'] = os.path.abspath(archive_path)
            self.assertNotEqual(os.path.abspath(archive_path), os.path.abspath(source))
            with open(archive_path, 'rb') as stream:
                self.assertEqual(stream.read(), b'A')
            # 模拟预检与解压之间源被原位替换为同长度 B
            with open(source, 'wb') as stream:
                stream.write(b'B')
            return self._fake_7z_manifest()

        def fake_extract(_sevenzip, archive_path, stage_dir, _is_canceled, _process_callback):
            seen['extract'] = os.path.abspath(archive_path)
            with open(archive_path, 'rb') as stream:
                data = stream.read()
            with open(os.path.join(stage_dir, 'doc.txt'), 'wb') as stream:
                stream.write(data)

        with mock.patch.object(main, '_inspect_7z_archive', side_effect=fake_inspect):
            with mock.patch.object(main, '_extract_7z_to_stage', side_effect=fake_extract):
                destination = main._transactional_extract_archive(source, sevenzip='fake7z')

        self.assertEqual(seen['inspect'], seen['extract'])
        self.assertEqual(read_text(destination), 'A')
        self.assertEqual(read_text(source), 'B')
        self.assert_no_staging()

    def test_7z_copy_failure_or_cancel_leaves_no_copy(self):
        source = os.path.join(self.root, 'sample.7z')
        with open(source, 'wb') as stream:
            stream.write(b'A')
        with mock.patch.object(
            main, '_ensure_archive_disk_space', side_effect=main.ArchiveSafetyError('空间不足')
        ):
            with self.assertRaises(main.ArchiveSafetyError):
                main._transactional_extract_archive(source, sevenzip='fake7z')
        self.assert_no_staging()
        with self.assertRaises(main.ArchiveExtractionCanceled):
            main._transactional_extract_archive(
                source,
                sevenzip='fake7z',
                is_canceled=lambda: True,
            )
        self.assert_no_staging()
        self.assertEqual(read_text(source), 'A')

    def test_private_copy_space_check_does_not_double_count_copy_size(self):
        source = os.path.join(self.root, 'sample.7z')
        with open(source, 'wb') as stream:
            stream.write(b'A')
        manifest = self._fake_7z_manifest()

        def fake_extract(_sevenzip, _archive, stage_dir, _cancel, _callback):
            with open(os.path.join(stage_dir, 'doc.txt'), 'wb') as stream:
                stream.write(b'A')

        free = main.ARCHIVE_DISK_SAFETY_MIN + 1
        usage = SimpleNamespace(free=free)
        with mock.patch.object(main, '_inspect_7z_archive', return_value=manifest):
            with mock.patch.object(main, '_extract_7z_to_stage', side_effect=fake_extract):
                with mock.patch.object(main.shutil, 'disk_usage', return_value=usage):
                    destination = main._transactional_extract_archive(
                        source, sevenzip='fake7z'
                    )
        self.assertEqual(read_text(destination), 'A')
        self.assert_no_staging()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows 文件共享保护')
    def test_private_copy_guard_blocks_rewrite_and_replace(self):
        source = os.path.join(self.root, 'sample.7z')
        with open(source, 'wb') as stream:
            stream.write(b'A')
        copy_dir, copy_path = main._make_private_archive_copy(source, lambda: False)
        try:
            guard = main._open_private_copy_guard(copy_path)
            try:
                with self.assertRaises(OSError):
                    with open(copy_path, 'wb') as stream:
                        stream.write(b'B')
                replacement = os.path.join(self.root, 'replacement.7z')
                with open(replacement, 'wb') as stream:
                    stream.write(b'B')
                with self.assertRaises(OSError):
                    os.replace(replacement, copy_path)
                self.assertEqual(read_text(copy_path), 'A')
            finally:
                main._close_private_copy_guard(guard)
        finally:
            main._cleanup_owned_tree(copy_dir, main._directory_identity(copy_dir))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows 文件共享保护')
    def test_7z_private_copy_in_place_change_is_aborted(self):
        source = os.path.join(self.root, 'sample.7z')
        with open(source, 'wb') as stream:
            stream.write(b'A')
        manifest = self._fake_7z_manifest()
        state = {'write_blocked': False, 'replace_blocked': False}

        def inspect_that_cannot_modify(_sevenzip, archive_path, _cancel, _callback):
            try:
                with open(archive_path, 'wb') as stream:
                    stream.write(b'B')
            except OSError:
                state['write_blocked'] = True
            replacement = os.path.join(self.root, 'replacement.7z')
            with open(replacement, 'wb') as stream:
                stream.write(b'B')
            try:
                os.replace(replacement, archive_path)
            except OSError:
                state['replace_blocked'] = True
            raise main.ArchiveSafetyError('模拟工作副本被改写，已中止')

        with mock.patch.object(
            main, '_inspect_7z_archive', side_effect=inspect_that_cannot_modify
        ):
            with self.assertRaises(main.ArchiveSafetyError):
                main._transactional_extract_archive(source, sevenzip='fake7z')
        self.assertTrue(state['write_blocked'])
        self.assertTrue(state['replace_blocked'])
        self.assertFalse(os.path.exists(os.path.join(self.root, 'doc.txt')))

    def test_7z_multivolume_archive_is_rejected_explicitly(self):
        source = os.path.join(self.root, 'sample.part1.rar')
        with open(source, 'wb') as stream:
            stream.write(b'A')
        with open(os.path.join(self.root, 'sample.part2.rar'), 'wb') as stream:
            stream.write(b'B')
        with self.assertRaises(main.ArchiveSafetyError) as context:
            main._transactional_extract_archive(source, sevenzip='fake7z')
        self.assertIn('分卷', str(context.exception))
        self.assert_no_staging()

    def test_readonly_staged_member_is_cleaned_after_validation_failure(self):
        archive = os.path.join(self.root, 'payload.zip')
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('doc.txt', 'payload')

        def fake_extract(source, manifest, stage_dir, is_canceled, progress_callback):
            path = os.path.join(stage_dir, 'doc.txt')
            with open(path, 'wb') as stream:
                stream.write(b'payload')
            os.chmod(path, stat.S_IREAD)
            raise main.ArchiveSafetyError('模拟校验失败')

        with mock.patch.object(main, '_extract_zip_to_stage', side_effect=fake_extract):
            with self.assertRaises(main.ArchiveSafetyError) as context:
                main._transactional_extract_archive(archive)
        message = str(context.exception)
        self.assertIn('模拟校验失败', message)
        self.assertNotIn('未能自动清理', message)
        self.assert_no_staging()
        self.assertFalse(os.path.exists(os.path.join(self.root, 'doc.txt')))

    def test_leftover_stage_is_reported_with_reason_and_path(self):
        archive = os.path.join(self.root, 'payload.zip')
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('doc.txt', 'payload')
        original_remove = main._remove_owned_tree

        def block_stage(path):
            if '.seavo-extract-' in path:
                raise PermissionError('locked')
            return original_remove(path)

        with mock.patch.object(main, '_remove_owned_tree', side_effect=block_stage):
            with mock.patch.object(
                main, '_validate_staged_tree',
                side_effect=main.ArchiveSafetyError('模拟校验失败'),
            ):
                with self.assertRaises(main.ArchiveSafetyError) as context:
                    main._transactional_extract_archive(archive)
        message = str(context.exception)
        self.assertIn('模拟校验失败', message)
        self.assertIn('.seavo-extract-', message)
        self.assertIn('手动删除', message)
        self.assertFalse(os.path.exists(os.path.join(self.root, 'doc.txt')))

    def test_committed_extraction_keeps_success_when_stage_cleanup_fails(self):
        archive = os.path.join(self.root, 'payload.zip')
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('doc.txt', 'payload')
        original_remove = main._remove_owned_tree

        def block_stage(path):
            if '.seavo-extract-' in path:
                raise PermissionError('locked')
            return original_remove(path)

        warnings = []
        with mock.patch.object(main, '_remove_owned_tree', side_effect=block_stage):
            destination = main._transactional_extract_archive(
                archive, cleanup_warning_callback=warnings.append
            )
        self.assertEqual(read_text(destination), 'payload')
        self.assertEqual(len(warnings), 1)
        self.assertIn('.seavo-extract-', warnings[0])
        self.assertIn('手动删除', warnings[0])

    def test_manifest_path_resource_limits(self):
        raw_entries = [{
            'name': 'a/b.txt',
            'size': 0,
            'compressed_size': 0,
            'is_dir': False,
        }]
        with mock.patch.object(main, 'ARCHIVE_MAX_PATH_NODES', 2):
            with mock.patch.object(main, 'ARCHIVE_MAX_PATH_CHARS', 8):
                manifest, _total_size = main._build_archive_manifest(raw_entries, 1)
        self.assertEqual(len(manifest), 1)

        with mock.patch.object(main, 'ARCHIVE_MAX_PATH_NODES', 1):
            with self.assertRaises(main.ArchiveSafetyError):
                main._build_archive_manifest(raw_entries, 1)
        with mock.patch.object(main, 'ARCHIVE_MAX_PATH_CHARS', 7):
            with self.assertRaises(main.ArchiveSafetyError):
                main._build_archive_manifest(raw_entries, 1)

    def test_7z_parser_rejects_missing_or_invalid_file_size(self):
        for size in ('', '\nSize = invalid', '\nSize = -1'):
            with self.subTest(size=size), self.assertRaises(main.ArchiveSafetyError):
                main._parse_7z_slt_output('Header\n----------\nPath = a.txt' + size)

    def test_7z_parser_flushes_last_record_without_blank_line(self):
        output = 'Header\n----------\nPath = a.txt\nSize = 3\nPacked Size = 2'
        entries = main._parse_7z_slt_output(output)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['name'], 'a.txt')
        self.assertEqual(entries[0]['size'], 3)

    def test_7z_parser_rejects_entry_overflow_at_eof(self):
        output = (
            'Header\n----------\nPath = a.txt\nSize = 1\n\n'
            'Path = b.txt\nSize = 1'
        )
        with mock.patch.object(main, 'ARCHIVE_MAX_ENTRIES', 1):
            with self.assertRaises(main.ArchiveSafetyError):
                main._parse_7z_slt_output(output)

    def test_7z_process_caps_stdout_and_stderr(self):
        for stream_name in ('stdout', 'stderr'):
            with self.subTest(stream=stream_name):
                script = (
                    f"import sys; sys.{stream_name}.write('x' * 131072); "
                    f'sys.{stream_name}.flush()'
                )
                with self.assertRaises(main.ArchiveSafetyError):
                    main._run_7z_process(
                        [sys.executable, '-c', script],
                        timeout=10,
                        max_output_bytes=4096,
                    )

    def test_real_7z_transaction_when_available(self):
        sevenzip = r'C:\Program Files\7-Zip\7z.exe'
        if not os.path.isfile(sevenzip):
            self.skipTest('7-Zip is not installed')
        source_dir = os.path.join(self.root, 'payload')
        os.mkdir(source_dir)
        filename = '中文 file with space.txt'
        with open(os.path.join(source_dir, filename), 'w', encoding='utf-8') as stream:
            stream.write('7z content')
        archive = os.path.join(self.root, 'payload.7z')
        result = subprocess.run(
            [sevenzip, 'a', '-bd', '-bb0', archive, source_dir],
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        destination = main._transactional_extract_archive(archive, sevenzip=sevenzip)

        self.assertTrue(os.path.isdir(destination))
        self.assertEqual(read_text(os.path.join(destination, filename)), '7z content')
        self.assert_no_staging()

class WindowsDeviceNameTests(unittest.TestCase):
    BAD_NAMES = (
        'CON', 'PRN', 'AUX', 'NUL',
        'CONIN$', 'CONOUT$', 'CON .txt', 'con.txt', 'CON.txt',
        'COM1', 'COM9', 'COM\u00b9', 'COM\u00b2', 'COM\u00b3',
        'LPT1', 'LPT9', 'LPT\u00b9', 'LPT\u00b3',
        'COM\u00b9.txt', 'LPT\u00b3.log',
    )
    GOOD_NAMES = ('COM10.txt', 'LPT10.log', 'COM0', '中文目录', 'console.txt')

    def test_validation_rejects_reserved_devices_and_allows_long_numbers(self):
        for name in self.BAD_NAMES:
            with self.subTest(name=name):
                self.assertIsNotNone(main._validate_windows_filename(name))
        for name in self.GOOD_NAMES:
            with self.subTest(name=name):
                self.assertIsNone(main._validate_windows_filename(name))

    def test_structure_folder_and_archive_path_share_the_same_rule(self):
        for name in self.BAD_NAMES:
            with self.subTest(name=name):
                self.assertIsNone(main._safe_structure_folder_name(name))
                with self.assertRaises(main.ArchiveSafetyError):
                    main._normalize_archive_member_path('dir/' + name)
        for name in self.GOOD_NAMES:
            with self.subTest(name=name):
                self.assertEqual(main._safe_structure_folder_name(name), name)
                self.assertEqual(
                    main._normalize_archive_member_path('dir/' + name),
                    ('dir', name),
                )


class PasteTargetTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT)
        self.root = self.temp_dir.name
        self.project_a = os.path.join(self.root, 'projectA')
        self.project_b = os.path.join(self.root, 'projectB')
        self.sub = os.path.join(self.project_a, 'sub')
        os.makedirs(self.sub)
        os.makedirs(self.project_b)
        self.file_path = os.path.join(self.sub, 'doc.txt')
        with open(self.file_path, 'w', encoding='utf-8') as stream:
            stream.write('x')

    def tearDown(self):
        self.temp_dir.cleanup()

    def _window(self, selected, primary=None, current=None, hidden=False):
        return SimpleNamespace(
            file_tree=SimpleNamespace(isHidden=lambda: hidden),
            current_folder=self.project_a if current is None else current,
            _get_selected_file_paths=lambda: list(selected),
            _get_primary_selected_file_path=lambda: primary,
            statusBar=mock.Mock(),
            paste_copy=mock.Mock(),
        )

    def test_target_resolution_for_file_folder_multi_and_empty(self):
        window = self._window([self.sub])
        self.assertEqual(main._resolve_paste_target(window), (self.sub, False))
        window = self._window([self.file_path])
        self.assertEqual(main._resolve_paste_target(window), (self.sub, False))
        window = self._window([self.sub, self.file_path], current=self.project_a)
        self.assertEqual(main._resolve_paste_target(window), (self.project_a, True))
        window = self._window([], primary=self.file_path)
        self.assertEqual(main._resolve_paste_target(window), (self.sub, False))
        window = self._window([], primary=None, current=self.project_b)
        self.assertEqual(main._resolve_paste_target(window), (self.project_b, False))
        window = self._window([self.file_path], hidden=True)
        self.assertEqual(main._resolve_paste_target(window), (None, False))

    def test_edit_menu_and_ctrl_v_paste_to_the_same_target(self):
        window = self._window([self.sub, self.file_path])
        main.MainWindow._edit_paste_copy(window)
        window.paste_copy.assert_called_once_with(self.project_a)
        self.assertIn(
            '多个项目',
            window.statusBar.return_value.showMessage.call_args.args[0],
        )

        window = self._window([self.file_path])
        self.assertTrue(main.MainWindow.paste_to_selected_target(window))
        window.paste_copy.assert_called_once_with(self.sub)

        window = self._window([], current=self.project_b)
        self.assertTrue(main.MainWindow.paste_to_selected_target(window))
        window.paste_copy.assert_called_once_with(self.project_b)

    def test_search_hidden_tree_does_not_paste(self):
        window = self._window([self.file_path], hidden=True)
        self.assertFalse(main.MainWindow.paste_to_selected_target(window))
        main.MainWindow._edit_paste_copy(window)
        window.paste_copy.assert_not_called()


class SaveVersionAvailabilityTests(unittest.TestCase):
    def _menu_window(self, paths, hidden=False):
        window = SimpleNamespace(
            file_tree=SimpleNamespace(isHidden=lambda: hidden),
            current_folder='C:/project',
            _get_selected_file_paths=lambda: list(paths),
            _has_pasteable_clipboard=lambda: False,
            copy_shortcut=None,
            paste_shortcut=None,
        )
        for name in (
            'edit_copy_action', 'edit_copy_full_action', 'edit_copy_rel_action',
            'edit_reveal_action', 'edit_zip_action', 'edit_paste_action',
            'edit_rename_action', 'edit_save_version_action', 'edit_terminal_action',
            'edit_extract_action', 'edit_archive_action', 'edit_recycle_action',
        ):
            setattr(window, name, mock.Mock())
        return window

    def test_save_version_enabled_only_for_single_regular_file(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            file_path = os.path.join(root, 'doc.txt')
            with open(file_path, 'w', encoding='utf-8') as stream:
                stream.write('x')
            other = os.path.join(root, 'other.txt')
            with open(other, 'w', encoding='utf-8') as stream:
                stream.write('y')
            cases = (
                ([file_path], False, True),
                ([root], False, False),
                ([file_path, other], False, False),
                ([], False, False),
                ([file_path], True, False),
            )
            for paths, hidden, expected in cases:
                with self.subTest(paths=paths, hidden=hidden):
                    window = self._menu_window(paths, hidden=hidden)
                    main.MainWindow._update_edit_menu_state(window)
                    window.edit_save_version_action.setEnabled.assert_called_once_with(expected)

    def test_direct_save_version_call_without_regular_file_gives_feedback(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            window = SimpleNamespace(
                _get_selected_file_paths=lambda: [root],
                statusBar=mock.Mock(),
                save_file_version=mock.Mock(),
            )
            main.MainWindow._edit_save_version(window)
            window.save_file_version.assert_not_called()
            self.assertIn(
                '单个可用文件',
                window.statusBar.return_value.showMessage.call_args.args[0],
            )

            stub = SimpleNamespace(statusBar=mock.Mock())
            before = set(os.listdir(root))
            main.MainWindow.save_file_version(stub, root)
            self.assertEqual(set(os.listdir(root)), before)
            self.assertIn(
                '单个可用文件',
                stub.statusBar.return_value.showMessage.call_args.args[0],
            )


class LongTempNameTests(unittest.TestCase):
    def test_long_target_names_do_not_fail_because_of_temp_name(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'source.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('payload')
            for length in (241, 242, 250):
                with self.subTest(length=length):
                    name = 'a' * (length - 4) + '.txt'
                    destination = os.path.join(root, name)
                    main._copy_file_exclusive(source, destination)
                    self.assertEqual(read_text(destination), 'payload')
            chinese = '中' * 240 + '.txt'
            destination = os.path.join(root, chinese)
            main._copy_file_exclusive(source, destination)
            self.assertEqual(read_text(destination), 'payload')
            leftovers = [
                name for name in os.listdir(root)
                if name.startswith('.seavo-copy-')
            ]
            self.assertEqual(leftovers, [])

    def test_failed_commit_cleans_short_temp_file(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'source.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('payload')
            destination = os.path.join(root, 'target.txt')
            with mock.patch.object(
                main.os, 'rename', side_effect=OSError(206, 'name too long')
            ):
                with self.assertRaises(OSError):
                    main._copy_file_exclusive(source, destination)
            self.assertFalse(os.path.exists(destination))
            leftovers = [
                name for name in os.listdir(root)
                if name.startswith('.seavo-copy-')
            ]
            self.assertEqual(leftovers, [])

    def test_safe_write_json_supports_long_config_name(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            # 247 字符的配置名：旧式“文件名做前缀”的临时名会超过 255，锁文件仍合法
            path = os.path.join(root, 'c' * 242 + '.json')
            stub = SimpleNamespace(
                CONFIG_FILE=None,
                COMMENTS_FILE=None,
                _save_error='',
                _settings_base=None,
                _comments_base={},
                make_file_hidden=lambda _path: None,
            )
            stub.safe_write_json = main.MainWindow.safe_write_json.__get__(stub)
            self.assertTrue(stub.safe_write_json(path, {'value': 1}))
            with open(path, encoding='utf-8') as stream:
                self.assertEqual(json.load(stream), {'value': 1})
            leftovers = [
                name for name in os.listdir(root)
                if name.startswith('.seavo-json-')
            ]
            self.assertEqual(leftovers, [])


class FileInUsePromptTests(unittest.TestCase):
    def test_in_use_error_message_offers_retry(self):
        message = main._format_file_operation_error(PermissionError(13, 'used'))
        self.assertIn('系统错误 13', message)
        self.assertIn('占用', message)
        self.assertIn('重试', message)
        normal = main._format_file_operation_error(FileNotFoundError(2, 'missing'))
        self.assertNotIn('占用', normal)

    def test_rename_in_use_shows_retry_hint(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'old.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('x')
            window = SimpleNamespace(
                _reset_preview=mock.Mock(),
                statusBar=mock.Mock(),
            )
            with mock.patch.object(main, 'RenameDialog') as dialog_class:
                dialog_class.return_value.exec_.return_value = True
                dialog_class.return_value.get_new_name.return_value = 'new.txt'
                with mock.patch.object(
                    main.os, 'rename', side_effect=PermissionError(13, 'used')
                ):
                    with mock.patch.object(main.QMessageBox, 'warning') as warning:
                        main.MainWindow.rename_item(window, path)
            message = warning.call_args.args[2]
            self.assertIn('重命名失败', message)
            self.assertIn('占用', message)
            self.assertIn('重试', message)


class DocumentPreviewBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT)
        self.root = self.temp_dir.name

    def tearDown(self):
        self.temp_dir.cleanup()

    def _make_xlsx(self, name, value='hello'):
        import openpyxl
        path = os.path.join(self.root, name)
        workbook = openpyxl.Workbook()
        workbook.active['A1'] = value
        workbook.save(path)
        workbook.close()
        return path

    def _make_docx(self, name, text='hello'):
        import docx
        path = os.path.join(self.root, name)
        document = docx.Document()
        document.add_paragraph(text)
        document.save(path)
        return path

    def test_small_office_files_preview_normally(self):
        xlsx = self._make_xlsx('small.xlsx', 'BOM数据')
        docx = self._make_docx('small.docx', '说明文字')
        self.assertIn('BOM数据', main._read_excel_preview(xlsx, '.xlsx'))
        self.assertIn('说明文字', main._read_word_preview(docx, '.docx'))

    def test_empty_and_corrupt_office_files_report_instead_of_raising(self):
        empty = os.path.join(self.root, 'empty.xlsx')
        with open(empty, 'wb'):
            pass
        corrupt = os.path.join(self.root, 'corrupt.xlsx')
        with open(corrupt, 'wb') as stream:
            stream.write(b'not a zip file')
        self.assertIn('已跳过预览', main._read_excel_preview(empty, '.xlsx'))
        self.assertIn('已跳过预览', main._read_excel_preview(corrupt, '.xlsx'))
        self.assertIn('已跳过预览', main._read_word_preview(empty, '.docx'))

    def test_missing_dependency_is_reported(self):
        path = self._make_xlsx('dep.xlsx')
        with mock.patch.object(main, 'load_workbook', None):
            self.assertIn('需要安装openpyxl', main._read_excel_preview(path, '.xlsx'))
        document = self._make_docx('dep.docx')
        with mock.patch.object(main, 'Document', None):
            self.assertIn('需要安装python-docx', main._read_word_preview(document, '.docx'))
        pdf = os.path.join(self.root, 'dep.pdf')
        with open(pdf, 'wb') as stream:
            stream.write(b'%PDF-1.4')
        with mock.patch.object(main, 'PdfReader', None):
            self.assertIn('需要安装PyPDF2', main._read_pdf_preview(pdf))

    def test_small_archive_with_declared_expansion_over_limit_skips_parser(self):
        xlsx = self._make_xlsx('expanded.xlsx')
        with mock.patch.object(main, 'PREVIEW_OFFICE_MAX_TOTAL_UNCOMPRESSED_BYTES', 100):
            with mock.patch.object(main, 'load_workbook') as loader:
                text = main._read_excel_preview(xlsx, '.xlsx')
        loader.assert_not_called()
        self.assertIn('原应用', text)
        self.assertIn('展开总量', text)
        document = self._make_docx('expanded.docx')
        with mock.patch.object(main, 'PREVIEW_OFFICE_MAX_TOTAL_UNCOMPRESSED_BYTES', 100):
            with mock.patch.object(main, 'Document') as document_loader:
                text = main._read_word_preview(document, '.docx')
        document_loader.assert_not_called()
        self.assertIn('展开总量', text)

    def test_overlong_cell_and_paragraph_are_truncated(self):
        xlsx = self._make_xlsx('long.xlsx', 'X' * 1000)
        with mock.patch.object(main, 'PREVIEW_DOCUMENT_MAX_CHARS', 200):
            text = main._read_excel_preview(xlsx, '.xlsx')
        self.assertIn('已截断显示', text)
        self.assertNotIn('X' * 1000, text)
        document = self._make_docx('long.docx', 'Y' * 1000)
        with mock.patch.object(main, 'PREVIEW_DOCUMENT_MAX_CHARS', 200):
            text = main._read_word_preview(document, '.docx')
        self.assertIn('已截断显示', text)
        self.assertNotIn('Y' * 1000, text)

    def test_independent_cell_and_paragraph_limits(self):
        xlsx = self._make_xlsx('celllimit.xlsx', 'X' * 1000)
        with mock.patch.object(main, 'PREVIEW_EXCEL_MAX_CELL_CHARS', 10):
            text = main._read_excel_preview(xlsx, '.xlsx')
        self.assertIn('已截断显示', text)
        self.assertNotIn('X' * 11, text)
        document = self._make_docx('paralimit.docx', 'Y' * 1000)
        with mock.patch.object(main, 'PREVIEW_DOCX_MAX_PARAGRAPH_CHARS', 10):
            text = main._read_word_preview(document, '.docx')
        self.assertIn('已截断显示', text)
        self.assertNotIn('Y' * 11, text)

    def test_pdf_page_limit_truncates_output(self):
        pdf = os.path.join(self.root, 'page.pdf')
        with open(pdf, 'wb') as stream:
            stream.write(b'%PDF-1.4')
        page = SimpleNamespace(extract_text=lambda: 'A' * 100)
        reader = SimpleNamespace(pages=[page])
        with mock.patch.object(main, 'PdfReader', return_value=reader):
            with mock.patch.object(main, 'PREVIEW_PDF_MAX_PAGE_CHARS', 10):
                text = main._read_pdf_preview(pdf)
        self.assertIn('本页内容过长', text)
        self.assertNotIn('A' * 11, text)

    def test_normal_multi_sheet_workbook_and_multiple_paragraphs(self):
        import openpyxl
        import docx
        xlsx = os.path.join(self.root, 'multi.xlsx')
        workbook = openpyxl.Workbook()
        workbook.active['A1'] = '第一表'
        workbook.active['A2'] = 'BOM'
        second = workbook.create_sheet('第二表')
        second['B2'] = '第二页数据'
        workbook.save(xlsx)
        workbook.close()
        text = main._read_excel_preview(xlsx, '.xlsx')
        self.assertIn('第一表', text)
        self.assertIn('BOM', text)
        self.assertIn('第二页数据', text)
        document_path = os.path.join(self.root, 'multi.docx')
        document = docx.Document()
        document.add_paragraph('第一段')
        document.add_paragraph('第二段')
        document.save(document_path)
        text = main._read_word_preview(document_path, '.docx')
        self.assertIn('第一段', text)
        self.assertIn('第二段', text)

    def test_pdf_size_limit_skips_reader_before_opening(self):
        pdf = os.path.join(self.root, 'large.pdf')
        with open(pdf, 'wb') as stream:
            stream.write(b'%PDF-1.4' + b'0' * 100)
        with mock.patch.object(main, 'PREVIEW_PDF_MAX_INPUT_BYTES', 10):
            with mock.patch.object(main, 'PdfReader') as reader:
                text = main._read_pdf_preview(pdf)
        reader.assert_not_called()
        self.assertIn('上限', text)

    def test_preview_releases_handles_before_renaming(self):
        xlsx = self._make_xlsx('rename.xlsx')
        main._read_excel_preview(xlsx, '.xlsx')
        renamed = xlsx + '.moved'
        os.rename(xlsx, renamed)
        self.assertTrue(os.path.isfile(renamed))
        document = self._make_docx('rename.docx')
        main._read_word_preview(document, '.docx')
        renamed_doc = document + '.moved'
        os.rename(document, renamed_doc)
        self.assertTrue(os.path.isfile(renamed_doc))


class ZipPreviewBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT)
        self.root = self.temp_dir.name

    def tearDown(self):
        self.temp_dir.cleanup()

    def _make_zip(self, name, entries):
        path = os.path.join(self.root, name)
        with zipfile.ZipFile(path, 'w') as archive:
            for entry in entries:
                archive.writestr(entry, b'')
        return path

    def test_parse_budget_rejects_before_zipfile_construction(self):
        path = self._make_zip('two.zip', ['a.txt', 'b.txt'])
        worker = main.ArchivePreviewThread(path, None, None)
        with mock.patch.object(main, 'PREVIEW_ZIP_MAX_PARSE_ENTRIES', 1):
            with mock.patch('zipfile.ZipFile') as zip_class:
                with self.assertRaises(main.ArchiveSafetyError) as context:
                    worker._read_preview()
        zip_class.assert_not_called()
        self.assertIn('解析上限', str(context.exception))

    def test_central_directory_budget_rejects_before_zipfile_construction(self):
        path = self._make_zip('two.zip', ['a.txt', 'b.txt'])
        worker = main.ArchivePreviewThread(path, None, None)
        with mock.patch.object(main, 'PREVIEW_ZIP_MAX_CENTRAL_DIRECTORY_BYTES', 1):
            with mock.patch('zipfile.ZipFile') as zip_class:
                with self.assertRaises(main.ArchiveSafetyError):
                    worker._read_preview()
        zip_class.assert_not_called()

    def test_zip_comment_is_accepted_and_metadata_mismatch_is_rejected(self):
        path = self._make_zip('comment.zip', ['a.txt'])
        with zipfile.ZipFile(path, 'a') as archive:
            archive.comment = b'x' * 1000
        self.assertEqual(main._read_zip_preview_directory_summary(path)[0], 1)

        with open(path, 'rb') as stream:
            data = bytearray(stream.read())
        eocd = data.rfind(b'PK\x05\x06')
        # 把 EOCD 的“本分卷条目数”改为与总数不一致，且不含 ZIP64 记录
        data[eocd + 8:eocd + 10] = (2).to_bytes(2, 'little')
        with open(path, 'wb') as stream:
            stream.write(data)
        with self.assertRaises(main.ArchiveSafetyError):
            main._read_zip_preview_directory_summary(path)

    def test_display_budget_truncates_5001_entries_after_budget_pass(self):
        path = self._make_zip('many.zip', ['e%05d.txt' % index for index in range(5001)])
        worker = main.ArchivePreviewThread(path, None, None)
        results = []
        worker.preview_ready.connect(results.append)
        worker.run()
        self.assertIn('条目数：5001', results[0])
        self.assertIn('仅列出前 5000 项', results[0])

    def test_declared_entry_count_must_match_central_directory_records(self):
        path = self._make_zip('mismatch.zip', ['a.txt', 'b.txt'])
        with open(path, 'rb') as stream:
            data = bytearray(stream.read())
        eocd = data.rfind(b'PK\x05\x06')
        data[eocd + 8:eocd + 10] = (1).to_bytes(2, 'little')
        data[eocd + 10:eocd + 12] = (1).to_bytes(2, 'little')
        with open(path, 'wb') as stream:
            stream.write(data)
        worker = main.ArchivePreviewThread(path, None, None)
        with self.assertRaises(main.ArchiveSafetyError) as context:
            worker._read_preview()
        self.assertIn('不一致', str(context.exception))

    def test_file_changed_after_budget_check_is_rejected(self):
        path = self._make_zip('changed.zip', ['a.txt'])
        original_check = main._check_zip_preview_budget

        def check_then_change(file_path):
            result = original_check(file_path)
            with open(file_path, 'ab') as stream:
                stream.write(b'x')
            return result

        worker = main.ArchivePreviewThread(path, None, None)
        with mock.patch.object(
            main, '_check_zip_preview_budget', side_effect=check_then_change
        ):
            with self.assertRaises(main.ArchiveSafetyError) as context:
                worker._read_preview()
        self.assertIn('预检后发生变化', str(context.exception))

    def test_zip64_directory_summary_and_preview(self):
        path = self._make_zip('zip64.zip', ['a.txt', 'b.txt'])
        with open(path, 'rb') as stream:
            data = bytes(stream.read())
        eocd = data.rfind(b'PK\x05\x06')
        (
            _disk, _cd_disk, _entries_disk, total,
            cd_size, cd_offset, _comment_len,
        ) = struct.unpack_from('<HHHHIIH', data, eocd + 4)
        prefix = data[:eocd]
        zip64_offset = len(prefix)
        zip64_eocd = struct.pack(
            '<4sQHHIIQQQQ',
            b'PK\x06\x06', 44, 45, 45, 0, 0,
            total, total, cd_size, cd_offset,
        )
        locator = struct.pack('<4sIQI', b'PK\x06\x07', 0, zip64_offset, 1)
        eocd_record = struct.pack(
            '<4sHHHHIIH',
            b'PK\x05\x06', 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0,
        )
        with open(path, 'wb') as stream:
            stream.write(prefix + zip64_eocd + locator + eocd_record)
        summary = main._read_zip_preview_directory_summary(path)
        self.assertEqual(summary[0], total)
        worker = main.ArchivePreviewThread(path, None, None)
        text = worker._read_preview()
        self.assertIn('条目数：2', text)
        self.assertIn('a.txt', text)


class ReleaseUrlTests(unittest.TestCase):
    def _open(self, url):
        with mock.patch.object(main.os, 'startfile', create=True) as startfile:
            main.MainWindow._open_url(SimpleNamespace(), url)
        self.assertTrue(startfile.called)
        return startfile.call_args[0][0]

    def test_allows_project_release_and_tag_pages(self):
        for url in (
            main.GITHUB_RELEASES_URL,
            main.GITHUB_RELEASES_URL + '/',
            main.GITHUB_RELEASES_URL + '/tag/v0.7.2',
        ):
            with self.subTest(url=url):
                self.assertEqual(self._open(url), url)

    def test_invalid_release_urls_fall_back_to_builtin_page(self):
        bad_values = [
            '',
            None,
            'https://',
            'ftp://github.com/FengBujue0104/SeavoExplorer/releases',
            'javascript:alert(1)',
            r'C:\temp\page.html',
            r'\\server\share\page.html',
            'file:///C:/temp/page.html',
            'https://github.com.evil.com/FengBujue0104/SeavoExplorer/releases',
            'https://github.com@evil.com/FengBujue0104/SeavoExplorer/releases',
            'https://github.com/FengBujue0104/OtherProject/releases',
            'http://github.com/FengBujue0104/SeavoExplorer/releases',
            'https://github.com/FengBujue0104/SeavoExplorer/releases?run=1',
            'https://github.com/FengBujue0104/SeavoExplorer/releases/tag/../../x',
            'https://github.com/FengBujue0104/SeavoExplorer/releases/tag/v 1',
            'https://github.com/FengBujue0104/SeavoExplorer/releases/download/v0.7.2/SeavoExplorer.exe',
        ]
        for url in bad_values:
            with self.subTest(url=url):
                opened = self._open(url)
                self.assertEqual(opened, main.GITHUB_RELEASES_URL)
                if url:
                    self.assertNotEqual(opened, url)

    def test_asset_cdn_host_is_still_allowed_for_downloads(self):
        url = 'https://objects.githubusercontent.com/github-production-release-asset/1/2'
        self.assertEqual(main._validate_network_url(url), url)

    def test_release_dialog_opens_the_normalized_page(self):
        stub = SimpleNamespace(_open_url=mock.Mock())

        class FakeBox(object):
            AcceptRole = 0
            RejectRole = 1
            Question = 2

            def __init__(self, parent):
                self.buttons = []

            def setWindowTitle(self, *args):
                pass

            def setIcon(self, *args):
                pass

            def setText(self, *args):
                pass

            def addButton(self, text, role):
                button = object()
                self.buttons.append(button)
                return button

            def setDefaultButton(self, *args):
                pass

            def exec_(self):
                pass

            def clickedButton(self):
                return self.buttons[0]

        with mock.patch.object(main, 'QMessageBox', FakeBox):
            accepted = main.MainWindow._ask_open_release_page(
                stub, '标题', '消息', 'https://evil.example/releases'
            )
        self.assertTrue(accepted)
        stub._open_url.assert_called_once_with(main.GITHUB_RELEASES_URL)


class RegexSafetyRegressionTests(unittest.TestCase):
    def test_rejects_brace_quantifier_bypasses(self):
        patterns = [
            r'^S(\d{1,2})+$',
            r'^S(\d{1,3})+$',
            r'^S(\d{1,2})*$',
            r'^S(\d{1,2}){1,}$',
            r'^S(\d{1,2}){2,}$',
            r'^S(\d{3,4})+$',
        ]
        for pattern in patterns:
            with self.subTest(pattern=pattern):
                ok, error = main._validate_project_regex(pattern)
                self.assertFalse(ok, pattern)
                self.assertIn('回溯', error)

    def test_rejects_adjacent_unbounded_repeats(self):
        pattern = r'^S(\d{3})(a*a*a*a*a*a*a*a*a*a*)b$'
        ok, error = main._validate_project_regex(pattern)
        self.assertFalse(ok)
        self.assertIn('回溯', error)

    def test_rejects_backreference_repeat(self):
        ok, error = main._validate_project_regex(r'^(a+)\1+$')
        self.assertFalse(ok)
        self.assertIn('回溯', error)

    def test_allows_common_safe_patterns(self):
        patterns = [
            main.DEFAULT_MB_RE_TEXT,
            main.DEFAULT_DB_RE_TEXT,
            r'^S(\d{3,4})(-\d+)?$',
            r'^S(\d{3,4})(?:-(.*))?$',
            r'^S(\d{2})+$',
            r'^S(\d{1,2}){2,10}$',
            r'^(ab)+$',
        ]
        for pattern in patterns:
            with self.subTest(pattern=pattern):
                ok, error = main._validate_project_regex(pattern)
                self.assertTrue(ok, '%s: %s' % (pattern, error))

    def test_resolve_regex_falls_back_for_unsafe_custom(self):
        pattern, fallback = main._resolve_regex(
            'custom', r'^S(\d{1,2})+$', main.DEFAULT_MB_RE
        )
        self.assertIs(pattern, main.DEFAULT_MB_RE)
        self.assertTrue(fallback)
        pattern, fallback = main._resolve_regex(
            'custom', r'^S(\d{3,4})$', main.DEFAULT_MB_RE
        )
        self.assertEqual(pattern.pattern, r'^S(\d{3,4})$')
        self.assertFalse(fallback)

    def test_optional_backreference_is_not_rejected(self):
        safe, error = main._is_regex_safe(r'^(a)\1?$')
        self.assertTrue(safe, error)

    def test_conditional_group_fails_closed(self):
        ok, error = main._validate_project_regex(r'^(a)?(?(1)b|c)$')
        self.assertFalse(ok)
        self.assertIn('回溯', error)

    def test_load_settings_warns_for_unsafe_regex(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = os.path.join(root, 'seavoexplorer.json')
            with open(cfg, 'w', encoding='utf-8') as stream:
                json.dump({
                    'project_paths': [],
                    'regex_state': 'custom',
                    'custom_mb_regex': r'^S(\d{1,2})+$',
                    'custom_db_regex': main.DEFAULT_DB_RE_TEXT,
                }, stream)

            class Stub(object):
                pass

            stub = Stub()
            for name in (
                '_init_default_settings',
                'load_settings',
                '_backup_corrupt_file',
                '_get_default_quick_access_paths',
            ):
                setattr(stub, name, getattr(main.MainWindow, name).__get__(stub))
            stub.CONFIG_FILE = cfg
            stub.app_dir = root
            stub._pending_load_warnings = []
            stub.load_settings()
            self.assertTrue(any('自定义项目正则无效' in item for item in stub._pending_load_warnings))
            _pattern, fallback = main._resolve_regex(
                stub.regex_state, stub.custom_mb_regex, main.DEFAULT_MB_RE
            )
            self.assertTrue(fallback)

    def test_rejects_bounded_nested_repeat_with_variable_inner(self):
        ok, error = main._validate_project_regex(r'^S(\d{3,4})(?:a{1,16}){16}b$')
        self.assertFalse(ok)
        self.assertIn('回溯', error)

    def test_resolve_regex_falls_back_for_bounded_nested_repeat(self):
        pattern, fallback = main._resolve_regex(
            'custom', r'^S(\d{3,4})(?:a{1,16}){16}b$', main.DEFAULT_MB_RE
        )
        self.assertIs(pattern, main.DEFAULT_MB_RE)
        self.assertTrue(fallback)

    def test_load_settings_falls_back_only_for_dangerous_category(self):
        safe_custom = r'^S(\d{4})$'
        with tempfile.TemporaryDirectory() as root:
            cfg = os.path.join(root, 'seavoexplorer.json')
            with open(cfg, 'w', encoding='utf-8') as stream:
                json.dump({
                    'project_paths': [],
                    'regex_state': 'custom',
                    'custom_mb_regex': r'^S(\d{3,4})(?:a{1,16}){16}b$',
                    'custom_db_regex': safe_custom,
                }, stream)

            class Stub(object):
                pass

            stub = Stub()
            for name in (
                '_init_default_settings',
                'load_settings',
                '_backup_corrupt_file',
                '_get_default_quick_access_paths',
            ):
                setattr(stub, name, getattr(main.MainWindow, name).__get__(stub))
            stub.CONFIG_FILE = cfg
            stub.app_dir = root
            stub._pending_load_warnings = []
            stub.load_settings()
            warnings = [item for item in stub._pending_load_warnings if '自定义项目正则无效' in item]
            self.assertEqual(len(warnings), 1)
            self.assertIn('主板', warnings[0])
            self.assertNotIn('子卡', warnings[0])
            # 原始危险规则不被静默清空
            self.assertEqual(stub.custom_mb_regex, r'^S(\d{3,4})(?:a{1,16}){16}b$')
            mb_pattern, mb_fallback = main._resolve_regex(
                stub.regex_state, stub.custom_mb_regex, main.DEFAULT_MB_RE
            )
            self.assertIs(mb_pattern, main.DEFAULT_MB_RE)
            self.assertTrue(mb_fallback)
            db_pattern, db_fallback = main._resolve_regex(
                stub.regex_state, stub.custom_db_regex, main.DEFAULT_DB_RE
            )
            self.assertEqual(db_pattern.pattern, safe_custom)
            self.assertFalse(db_fallback)


class TextPreviewEncodingTests(unittest.TestCase):
    def test_incomplete_multibyte_tail_is_not_decoded_as_another_encoding(self):
        for encoding in ('utf-8-sig', 'utf-8', 'gbk', 'utf-16', 'utf-32'):
            with self.subTest(encoding=encoding):
                data = '中文末'.encode(encoding)[:-1]
                self.assertEqual(main._decode_text_bytes(data, truncated=True), '中文')

    def test_utf8_and_gbk_round_trip(self):
        text = '项目文件说明'
        self.assertEqual(main._decode_text_bytes(text.encode('utf-8')), text)
        self.assertEqual(main._decode_text_bytes(text.encode('gbk')), text)

    def test_utf8_bom_is_stripped(self):
        text = '中文内容'
        self.assertEqual(
            main._decode_text_bytes(b'\xef\xbb\xbf' + text.encode('utf-8')),
            text,
        )

    def test_gbk_ambiguous_common_characters_prefer_gbk(self):
        for text in ('一', '目录', '说明', '版本'):
            with self.subTest(text=text):
                self.assertEqual(main._decode_text_bytes(text.encode('gbk')), text)

    def test_utf8_chinese_is_not_misdetected(self):
        text = '说明文档项目版本'
        self.assertEqual(main._decode_text_bytes(text.encode('utf-8')), text)

    def test_preview_text_strips_bom_and_reports_truncation(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'bom.txt')
            with open(path, 'w', encoding='utf-8-sig') as stream:
                stream.write('中文')
            reader = main.MainWindow._read_text_preview
            self.assertEqual(reader(path), '中文')

            with mock.patch.object(main.os.path, 'getsize', return_value=2 * 1024 * 1024):
                content = reader(path)
            self.assertIn('文件过大', content)


class ZipCreationTests(unittest.TestCase):
    def _stub(self):
        class Stub(object):
            pass

        stub = Stub()
        stub._create_unique_zip_path = main.MainWindow._create_unique_zip_path.__get__(stub)
        stub._write_path_to_zip = main.MainWindow._write_path_to_zip.__get__(stub)
        return stub

    def test_unreadable_directory_aborts_and_removes_incomplete_zip(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, 'tree')
            os.mkdir(source)
            with mock.patch.object(os, 'scandir', side_effect=PermissionError('denied')):
                with self.assertRaises(PermissionError):
                    main.MainWindow._build_zip_file(self._stub(), root, 'out', [source], root, lambda: False)
            self.assertEqual(os.listdir(root), ['tree'])

    def test_directory_entries_are_unique(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'tree', 'inner'))
            with open(os.path.join(root, 'tree', 'inner', 'f.txt'), 'w', encoding='utf-8') as stream:
                stream.write('x')
            stub = self._stub()
            zip_path, _name = stub._create_unique_zip_path(root, 'tree')
            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as archive:
                stub._write_path_to_zip(archive, os.path.join(root, 'tree'), root)
            names = zipfile.ZipFile(zip_path).namelist()
            self.assertEqual(names, ['tree/', 'tree/inner/', 'tree/inner/f.txt'])
            self.assertEqual(len(names), len(set(names)))

    def test_single_file_has_no_directory_entry(self):
        with tempfile.TemporaryDirectory() as root:
            source = os.path.join(root, 'only.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('x')
            stub = self._stub()
            zip_path, _name = stub._create_unique_zip_path(root, 'only')
            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as archive:
                stub._write_path_to_zip(archive, source, root)
            self.assertEqual(zipfile.ZipFile(zip_path).namelist(), ['only.txt'])


    def test_parent_and_child_selection_deduplicates_and_excludes_output(self):
        with tempfile.TemporaryDirectory() as root:
            tree = os.path.join(root, 'tree')
            inner = os.path.join(tree, 'inner')
            os.makedirs(inner)
            child = os.path.join(inner, 'f.txt')
            with open(child, 'w', encoding='utf-8') as stream:
                stream.write('x')
            stub = self._stub()
            stub.statusBar = lambda: SimpleNamespace(showMessage=lambda *args: None)
            stub.add_paths_to_zip = main.MainWindow.add_paths_to_zip.__get__(stub)
            stub.add_paths_to_zip([tree, child])
            zip_path = os.path.join(root, '选中文件.zip')
            names = zipfile.ZipFile(zip_path).namelist()
            self.assertEqual(names, ['tree/', 'tree/inner/', 'tree/inner/f.txt'])
            self.assertEqual(len(names), len(set(names)))

    def test_member_conflict_key_detects_same_source_and_different_source(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'doc.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('x')
            stub = self._stub()
            seen = {}
            self.assertTrue(main._record_zip_member(seen, 'doc.txt', source))
            self.assertFalse(main._record_zip_member(seen, 'doc.txt', source))
            other = os.path.join(root, 'other.txt')
            with open(other, 'w', encoding='utf-8') as stream:
                stream.write('y')
            self.assertTrue(main._record_zip_member(seen, 'straße.txt', source))
            self.assertFalse(main._record_zip_member(seen, 'STRASSE.txt', source))
            with self.assertRaises(main.ArchiveSafetyError):
                main._record_zip_member(seen, 'STRASSE.txt', other)

    def test_synthetic_case_and_file_directory_conflicts_are_rejected(self):
        def raw(name, is_dir=False):
            return {
                'name': name, 'size': 1, 'compressed_size': 1,
                'is_dir': is_dir, 'encrypted': False,
                'is_link': False, 'is_special': False,
            }

        for names in (
            ('straße.txt', 'STRASSE.txt'),
            ('A.txt', 'a.txt'),
            ('Dir', 'dir/file.txt'),
            ('a', 'a/b.txt'),
        ):
            with self.subTest(names=names):
                with self.assertRaises(main.ArchiveSafetyError):
                    main._build_archive_manifest(
                        [raw(names[0]), raw(names[1])],
                        100,
                    )

    def test_created_archive_round_trips_through_this_program(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            tree = os.path.join(root, 'tree')
            inner = os.path.join(tree, 'inner')
            os.makedirs(inner)
            with open(os.path.join(inner, 'f.txt'), 'w', encoding='utf-8') as stream:
                stream.write('payload')
            stub = self._stub()
            zip_path, _name, skipped, _undo = main.MainWindow._build_zip_file(
                stub, root, 'out', [tree], root, lambda: False,
            )
            self.assertEqual(skipped, [])
            destination = main._transactional_extract_archive(zip_path)
            self.assertEqual(
                read_text(os.path.join(destination, 'inner', 'f.txt')), 'payload'
            )

class FolderStructureNormalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def test_partial_dict_is_completed_consistently(self):
        parent = main.QWidget()
        parent.folder_structure = {'version': '03', 'selected_folders': {'BOM': True}}
        dialog = main.NewStructureDialog(project_folder=None, parent=parent)
        self.assertEqual(set(dialog.selected_folders), set(main.DEFAULT_STRUCTURE_FOLDERS))
        self.assertTrue(all(
            dialog.folder_checkboxes[name].isChecked()
            for name in main.DEFAULT_STRUCTURE_FOLDERS
        ))
        self.assertEqual(
            set(dialog.get_structure_info()['selected_folders']),
            set(main.DEFAULT_STRUCTURE_FOLDERS),
        )
        self.assertIn('SCH', dialog.preview_text.toPlainText())

    def test_list_and_non_dict_fall_back_to_defaults(self):
        normalized = main._normalize_folder_structure(['BOM'])
        self.assertEqual(
            set(normalized['selected_folders']),
            set(main.DEFAULT_STRUCTURE_FOLDERS),
        )
        parent = main.QWidget()
        parent.folder_structure = ['BOM']
        dialog = main.NewStructureDialog(project_folder=None, parent=parent)
        self.assertTrue(all(
            dialog.folder_checkboxes[name].isChecked()
            for name in main.DEFAULT_STRUCTURE_FOLDERS
        ))

    def test_custom_folders_filtered_and_version_normalized(self):
        normalized = main._normalize_folder_structure({
            'version': '7',
            'selected_folders': {'BOM': 'false'},
            'custom_folders': ['A', '', 1, ' B ', '..', 'C:/abs', 'nested/child'],
        })
        self.assertEqual(normalized['version'], '07')
        self.assertFalse(normalized['selected_folders']['BOM'])
        self.assertEqual(normalized['custom_folders'], ['A', 'B'])
        self.assertIsNone(main._safe_structure_folder_name('..'))
        self.assertIsNone(main._safe_structure_folder_name('C:/abs'))
        self.assertEqual(main._safe_structure_folder_name(' 物料 '), '物料')

    def test_load_settings_normalizes_folder_structure(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = os.path.join(root, 'seavoexplorer.json')
            with open(cfg, 'w', encoding='utf-8') as stream:
                json.dump({'folder_structure': {'selected_folders': ['BOM']}}, stream)

            class Stub(object):
                pass

            stub = Stub()
            for name in (
                '_init_default_settings',
                'load_settings',
                '_backup_corrupt_file',
                '_get_default_quick_access_paths',
            ):
                setattr(stub, name, getattr(main.MainWindow, name).__get__(stub))
            stub.CONFIG_FILE = cfg
            stub.app_dir = root
            stub._pending_load_warnings = []
            stub.load_settings()
            self.assertIsInstance(stub.folder_structure, dict)
            self.assertEqual(
                set(stub.folder_structure['selected_folders']),
                set(main.DEFAULT_STRUCTURE_FOLDERS),
            )




class OccupancyAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def test_explorer_select_command_keeps_path_as_own_argument(self):
        path = os.path.join(r'D:\资料', 'file with space.dsn')
        cmd = main._explorer_select_command(path)
        self.assertEqual(len(cmd), 3)
        self.assertTrue(cmd[0].lower().endswith('explorer.exe'))
        self.assertEqual(os.path.basename(cmd[0]).lower(), 'explorer.exe')
        self.assertEqual(cmd[1], '/select,')
        self.assertEqual(cmd[2], os.path.normpath(os.path.abspath(path)))
        self.assertNotIn(cmd[2], cmd[1])
        self.assertFalse(cmd[1].startswith('/select,' + cmd[2][:3]))

    def test_explorer_select_command_preserves_spaces_chinese_and_unc(self):
        local = os.path.join(r'D:\原理图 资料', 'S1200 (1).dsn')
        cmd = main._explorer_select_command(local)
        self.assertEqual(cmd[1], '/select,')
        self.assertEqual(cmd[2], os.path.normpath(os.path.abspath(local)))
        self.assertIn('原理图 资料', cmd[2])
        self.assertIn('S1200 (1).dsn', cmd[2])

        unc = r'\\server\share\原理图\a.dsn'
        cmd = main._explorer_select_command(unc)
        self.assertEqual(cmd[1], '/select,')
        self.assertEqual(cmd[2], os.path.normpath(os.path.abspath(unc)))
        self.assertTrue(cmd[2].startswith('\\\\') or cmd[2].startswith('//'))
        self.assertIn('原理图', cmd[2])

    def test_relative_path_inside_root_and_different_drive(self):
        root = r'D:\proj\S1200'
        inside = os.path.join(root, 'BOM', 'a.txt')
        self.assertEqual(
            main._relative_path_for_display(root, inside),
            os.path.join('BOM', 'a.txt'),
        )
        self.assertEqual(
            main._relative_path_for_display(root, root),
            '.',
        )
        outside = r'E:\other\a.txt'
        self.assertEqual(
            main._relative_path_for_display(root, outside),
            os.path.normpath(os.path.abspath(outside)),
        )

    def test_collect_largest_files_returns_top_n_sorted(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            sizes = {
                'tiny.bin': 10,
                'small.bin': 20,
                'mid.bin': 40,
                'big.bin': 80,
                'huge.bin': 160,
            }
            os.makedirs(os.path.join(root, 'sub'))
            for name, size in sizes.items():
                target = os.path.join(root, 'sub' if name == 'huge.bin' else '', name)
                with open(target, 'wb') as stream:
                    stream.write(b'x' * size)
            payload = main._collect_largest_files(root, top_n=3)
            names = [os.path.basename(item['path']) for item in payload['items']]
            self.assertEqual(names, ['huge.bin', 'big.bin', 'mid.bin'])
            self.assertEqual(payload['count'], 5)
            self.assertEqual(payload['total'], 10 + 20 + 40 + 80 + 160)
            self.assertFalse(payload['truncated'])
            self.assertEqual(payload['items'][0]['rel'], os.path.join('sub', 'huge.bin'))

    def test_collect_largest_files_skips_reparse_dirs_and_files(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            keep = os.path.join(root, 'keep.bin')
            skip_dir = os.path.join(root, 'skipdir')
            os.makedirs(skip_dir)
            skipped_in_dir = os.path.join(skip_dir, 'nested.bin')
            skip_file = os.path.join(root, 'link.bin')
            with open(keep, 'wb') as stream:
                stream.write(b'a' * 10)
            with open(skipped_in_dir, 'wb') as stream:
                stream.write(b'b' * 100)
            with open(skip_file, 'wb') as stream:
                stream.write(b'c' * 80)

            def fake_reparse(path):
                name = os.path.basename(path)
                return name in ('skipdir', 'link.bin')

            with mock.patch.object(main, '_is_reparse_point', side_effect=fake_reparse):
                payload = main._collect_largest_files(root, top_n=10)
            names = [os.path.basename(item['path']) for item in payload['items']]
            self.assertEqual(names, ['keep.bin'])
            self.assertEqual(payload['count'], 1)

    def test_collect_largest_files_canceled_returns_none(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'a.bin')
            with open(path, 'wb') as stream:
                stream.write(b'x')
            self.assertIsNone(main._collect_largest_files(root, is_canceled=lambda: True))

    def test_copy_path_texts_does_not_update_file_clipboard(self):
        class Stub(object):
            clipboard_paths = ['keep-me']
            clipboard_path = 'keep-me'

            def statusBar(self):
                return SimpleNamespace(showMessage=lambda *args, **kwargs: None)

        stub = Stub()
        stub._copy_path_texts_to_clipboard = main.MainWindow._copy_path_texts_to_clipboard.__get__(stub)
        with mock.patch.object(main.QApplication, 'clipboard') as clipboard_factory:
            clipboard = mock.Mock()
            clipboard_factory.return_value = clipboard
            ok = stub._copy_path_texts_to_clipboard([r'D:\资料\a.dsn', r'D:\资料\b.dsn'], '完整路径')
        self.assertTrue(ok)
        clipboard.setText.assert_called_once_with(r'D:\资料\a.dsn' + '\n' + r'D:\资料\b.dsn')
        self.assertEqual(stub.clipboard_paths, ['keep-me'])
        self.assertEqual(stub.clipboard_path, 'keep-me')



class UndoActionTests(unittest.TestCase):
    def test_rename_retargets_descendants_but_not_similar_sibling(self):
        window = self._window()
        old, new = r'C:\data\old', r'C:\data\renamed'
        child = os.path.join(old, 'S100')
        sibling = old + 'er'
        window.comments = {child: 'keep', sibling: 'unrelated'}
        window.pinned_folders = [child, sibling]
        window.hidden_folders = [os.path.join(child, 'M200')]
        window.last_project_path = child
        window.quick_access_paths = [('quick', child, True)]
        window._refresh_quick_access_toolbar = mock.Mock()
        window._retarget_persisted_path(old, new)
        moved = os.path.join(new, 'S100')
        self.assertEqual(window.comments, {moved: 'keep', sibling: 'unrelated'})
        self.assertEqual(window.pinned_folders, [moved, sibling])
        self.assertEqual(window.last_project_path, moved)
        self.assertEqual(window.hidden_folders, [os.path.join(moved, 'M200')])
        self.assertEqual(window.quick_access_paths, [('quick', moved, True)])
        window._retarget_persisted_path(new, old)
        self.assertEqual(window.comments[child], 'keep')

    def test_same_size_edit_with_restored_mtime_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'board.dsn')
            with open(path, 'wb') as stream:
                stream.write(b'old')
            before = os.stat(path)
            record = main._make_undo_create([path])
            with open(path, 'r+b') as stream:
                stream.write(b'new')
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            confirm = mock.Mock(return_value=False)
            recycle = mock.Mock()
            main._apply_undo_create_paths([path], recycle, record['identities'], record['states'], confirm)
            confirm.assert_called_once_with(path, False)
            recycle.assert_not_called()

    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def _window(self):
        class Stub(object):
            def __init__(self):
                self._undo_stack = []
                self.undo_action = None
                self.comments = {}
                self.pinned_folders = []
                self.hidden_folders = []
                self.current_folder = None
                self.last_project_path = None
                self.settings = {}
                self.include_subfolders = False
                self.messages = []

            def _reset_preview(self):
                pass

            def statusBar(self):
                return SimpleNamespace(showMessage=lambda *args, **kwargs: self.messages.append(args[0] if args else ''))

            def save_comments(self):
                pass

            def save_settings_to_file(self, settings, include_subfolders):
                pass

        stub = Stub()
        stub._push_undo = main.MainWindow._push_undo.__get__(stub)
        stub._refresh_undo_action = main.MainWindow._refresh_undo_action.__get__(stub)
        stub._retarget_persisted_path = main.MainWindow._retarget_persisted_path.__get__(stub)
        stub.undo_last_action = main.MainWindow.undo_last_action.__get__(stub)
        stub._apply_undo_record = main.MainWindow._apply_undo_record.__get__(stub)
        stub._paste_single = main.MainWindow._paste_single.__get__(stub)
        stub.archive_to_old_folder = main.MainWindow.archive_to_old_folder.__get__(stub)
        return stub

    def test_replacement_at_same_path_is_never_undone(self):
        for kind in ('create', 'rename', 'move'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
                current = os.path.join(root, 'current.txt')
                original = os.path.join(root, 'original.txt')
                with open(current, 'w', encoding='utf-8') as stream:
                    stream.write('old')
                records = {
                    'create': main._make_undo_create([current]),
                    'rename': main._make_undo_rename(current, original),
                    'move': main._make_undo_move([(original, current)]),
                }
                window = self._window()
                window._push_undo(records[kind])
                os.rename(current, os.path.join(root, 'retained.txt'))
                with open(current, 'w', encoding='utf-8') as stream:
                    stream.write('replacement')
                backend = mock.Mock()
                with mock.patch.object(main, '_load_strict_recycle_backend', return_value=backend):
                    with mock.patch.object(main.QMessageBox, 'warning'):
                        self.assertFalse(window.undo_last_action())
                backend.assert_not_called()
                self.assertEqual(read_text(current), 'replacement')
                self.assertFalse(os.path.exists(original))
                self.assertFalse(window._undo_stack)

    def test_failed_directory_copy_leaves_no_partial_destination(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'source')
            destination = os.path.join(root, 'destination')
            os.mkdir(source)
            os.mkdir(destination)
            def partial_copy(_source, staged, **_kwargs):
                os.makedirs(staged, exist_ok=True)
                with open(os.path.join(staged, 'partial.txt'), 'w', encoding='utf-8') as stream:
                    stream.write('partial')
                raise PermissionError('second file unavailable')
            with mock.patch.object(main.shutil, 'copytree', side_effect=partial_copy):
                with self.assertRaises(PermissionError):
                    self._window()._paste_single(source, destination)
            self.assertEqual(os.listdir(destination), [])

    def test_partial_archive_keeps_undo_for_completed_items(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            first, second = [os.path.join(root, name) for name in ('first.txt', 'second.txt')]
            for path in (first, second):
                with open(path, 'w', encoding='utf-8') as stream:
                    stream.write('original')
            window = self._window()
            rename = os.rename
            def move(source, destination):
                if source == second:
                    raise PermissionError('second file unavailable')
                return rename(source, destination)
            with mock.patch.object(main.os, 'rename', side_effect=move):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    window.archive_to_old_folder([first, second])
            warning.assert_called_once()
            self.assertEqual(len(window._undo_stack), 1)
            self.assertFalse(os.path.exists(first))
            self.assertTrue(window.undo_last_action())
            self.assertEqual(read_text(first), 'original')
            self.assertEqual(read_text(second), 'original')

    def test_undo_rename_restores_original_name(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            original = os.path.join(root, 'a.txt')
            current = os.path.join(root, 'b.txt')
            with open(original, 'w', encoding='utf-8') as stream:
                stream.write('x')
            os.rename(original, current)
            window = self._window()
            window._push_undo(main._make_undo_rename(current, original, '重命名'))
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                ok = window.undo_last_action()
            self.assertTrue(ok)
            self.assertTrue(os.path.exists(original))
            self.assertFalse(os.path.exists(current))
            self.assertEqual(window._undo_stack, [])
            warning.assert_not_called()

    def test_undo_rename_refuses_when_original_occupied(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            original = os.path.join(root, 'a.txt')
            current = os.path.join(root, 'b.txt')
            with open(original, 'w', encoding='utf-8') as stream:
                stream.write('keep')
            with open(current, 'w', encoding='utf-8') as stream:
                stream.write('new')
            window = self._window()
            bottom_current = os.path.join(root, 'bottom-current.txt')
            bottom_original = os.path.join(root, 'bottom-original.txt')
            window._push_undo(main._make_undo_rename(bottom_current, bottom_original, '底层'))
            window._push_undo(main._make_undo_rename(current, original, '重命名'))
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                ok = window.undo_last_action()
            self.assertFalse(ok)
            self.assertTrue(os.path.exists(original))
            self.assertTrue(os.path.exists(current))
            self.assertEqual(read_text(original), 'keep')
            self.assertEqual(read_text(current), 'new')
            self.assertEqual(len(window._undo_stack), 2)
            self.assertEqual(window._undo_stack[0]['current'], bottom_current)
            self.assertEqual(window._undo_stack[1]['current'], current)
            self.assertEqual(window._undo_stack[1]['original'], original)
            warning.assert_called_once()
            with mock.patch.object(main.QMessageBox, 'warning') as warning_again:
                ok_again = window.undo_last_action()
            self.assertFalse(ok_again)
            self.assertEqual(len(window._undo_stack), 2)
            self.assertEqual(read_text(original), 'keep')
            self.assertEqual(read_text(current), 'new')
            warning_again.assert_called_once()
            os.remove(original)
            with mock.patch.object(main.QMessageBox, 'warning') as warning_final:
                ok_final = window.undo_last_action()
            self.assertTrue(ok_final)
            self.assertFalse(os.path.exists(current))
            self.assertEqual(read_text(original), 'new')
            self.assertEqual(len(window._undo_stack), 1)
            self.assertEqual(window._undo_stack[0]['current'], bottom_current)
            warning_final.assert_not_called()

    def test_modified_file_and_directory_need_confirmation(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            folder = os.path.join(root, 'copy')
            os.mkdir(folder)
            target = os.path.join(root, 'version.txt')
            with open(target, 'wb') as stream:
                stream.write(b'old')
            window = self._window()
            window._push_undo(main._make_undo_create([target, folder]))
            with open(target, 'ab') as stream:
                stream.write(b' changes')
            with open(os.path.join(folder, 'new.txt'), 'wb') as stream:
                stream.write(b'new')
            with mock.patch.object(main, '_load_strict_recycle_backend'), \
                    mock.patch.object(main, '_send_path_to_recycle_strict') as recycle, \
                    mock.patch.object(main.QMessageBox, 'question', return_value=main.QMessageBox.No) as ask:
                self.assertFalse(window.undo_last_action())
                self.assertEqual(ask.call_count, 2)
                recycle.assert_not_called()
                self.assertEqual(window._undo_stack[-1]['paths'], [target, folder])
                ask.return_value = main.QMessageBox.Yes
                self.assertTrue(window.undo_last_action())
                self.assertEqual(recycle.call_count, 2)

    def test_replacement_during_confirmation_is_not_recycled(self):
        with tempfile.TemporaryDirectory() as root:
            folder = os.path.join(root, 'copy')
            os.mkdir(folder)
            record = main._make_undo_create([folder])

            def replace(path, directory):
                os.rename(path, path + '.old')
                os.mkdir(path)
                return True

            recycle = mock.Mock()
            main._apply_undo_create_paths([folder], recycle, record['identities'], record['states'], replace)
            recycle.assert_not_called()

    def test_batch_paste_records_identity_before_next_copy(self):
        with tempfile.TemporaryDirectory() as root:
            window = self._window()
            window._get_clipboard_source_paths = lambda: ['first', 'second']
            first = os.path.join(root, 'first')

            def copy(source, target, is_canceled):
                if source == 'second':
                    os.rename(first, first + '.original')
                    with open(first, 'wb') as stream:
                        stream.write(b'unrelated')
                dest = os.path.join(target, source)
                with open(dest, 'wb') as stream:
                    stream.write(b'copy')
                return dest

            window._paste_single = copy
            with mock.patch.object(main, '_run_with_progress', side_effect=lambda title, work: work(lambda: False)):
                main.MainWindow.paste_copy(window, root)
            record = window._undo_stack[-1]
            self.assertFalse(main._identity_matches(first, record['identities'][first]))

    def test_archive_records_identity_before_next_move(self):
        with tempfile.TemporaryDirectory() as root:
            window = self._window()
            sources = [os.path.join(root, name) for name in ('first', 'second')]
            for path in sources:
                with open(path, 'wb') as stream:
                    stream.write(b'copy')
            first = os.path.join(root, 'old', 'first')
            rename = os.rename

            def move(source, dest):
                if source == sources[1]:
                    rename(first, first + '.original')
                    with open(first, 'wb') as stream:
                        stream.write(b'unrelated')
                rename(source, dest)

            with mock.patch.object(os, 'rename', side_effect=move):
                main.MainWindow.archive_to_old_folder(window, sources)
            record = window._undo_stack[-1]
            self.assertFalse(main._identity_matches(first, record['identities'][first]))

    def test_undo_create_uses_recycle_backend(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            created = os.path.join(root, 'copy.txt')
            with open(created, 'w', encoding='utf-8') as stream:
                stream.write('x')
            recycled = []

            def fake_backend(path):
                recycled.append(path)
                os.remove(path)

            window = self._window()
            window._push_undo(main._make_undo_create([created], '粘贴副本'))
            with mock.patch.object(main, '_load_strict_recycle_backend', return_value=fake_backend):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    ok = window.undo_last_action()
            self.assertTrue(ok)
            self.assertEqual(recycled, [created])
            self.assertFalse(os.path.exists(created))
            self.assertEqual(window._undo_stack, [])
            warning.assert_not_called()

    def test_undo_create_keeps_file_when_recycle_fails(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            created = os.path.join(root, 'copy.txt')
            with open(created, 'w', encoding='utf-8') as stream:
                stream.write('keep-me')

            def fake_backend(path):
                raise OSError('recycle unavailable')

            window = self._window()
            window._push_undo(main._make_undo_create([created], '保存版本'))
            with mock.patch.object(main, '_load_strict_recycle_backend', return_value=fake_backend):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    ok = window.undo_last_action()
            self.assertFalse(ok)
            self.assertTrue(os.path.exists(created))
            self.assertEqual(read_text(created), 'keep-me')
            self.assertEqual(len(window._undo_stack), 1)
            self.assertEqual(window._undo_stack[0]['kind'], 'create')
            self.assertEqual(window._undo_stack[0]['paths'], [created])
            warning.assert_called_once()
            with mock.patch.object(main, '_load_strict_recycle_backend', return_value=fake_backend):
                with mock.patch.object(main.QMessageBox, 'warning') as warning_again:
                    ok_again = window.undo_last_action()
            self.assertFalse(ok_again)
            self.assertTrue(os.path.exists(created))
            self.assertEqual(read_text(created), 'keep-me')
            self.assertEqual(len(window._undo_stack), 1)
            warning_again.assert_called_once()

    def test_undo_archive_moves_file_back(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'a.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('x')
            window = self._window()
            with mock.patch.object(main.QMessageBox, 'information') as info:
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    window.archive_to_old_folder([path])
            archived = os.path.join(root, 'old', 'a.txt')
            self.assertTrue(os.path.exists(archived))
            self.assertFalse(os.path.exists(path))
            info.assert_not_called()
            warning.assert_not_called()
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                ok = window.undo_last_action()
            self.assertTrue(ok)
            self.assertTrue(os.path.exists(path))
            self.assertFalse(os.path.exists(archived))
            self.assertEqual(window._undo_stack, [])
            warning.assert_not_called()

    def test_undo_archive_refuses_when_original_occupied(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            original = os.path.join(root, 'a.txt')
            current = os.path.join(root, 'old', 'a.txt')
            os.makedirs(os.path.join(root, 'old'))
            with open(original, 'w', encoding='utf-8') as stream:
                stream.write('keep')
            with open(current, 'w', encoding='utf-8') as stream:
                stream.write('archived')
            window = self._window()
            window._push_undo(main._make_undo_move([(original, current)], '归档到 old/'))
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                ok = window.undo_last_action()
            self.assertFalse(ok)
            self.assertEqual(read_text(original), 'keep')
            self.assertEqual(read_text(current), 'archived')
            self.assertEqual(len(window._undo_stack), 1)
            self.assertEqual(window._undo_stack[0]['kind'], 'move')
            self.assertEqual(window._undo_stack[0]['pairs'], [(original, current)])
            warning.assert_called_once()
            os.remove(original)
            with mock.patch.object(main.QMessageBox, 'warning') as warning_again:
                ok_again = window.undo_last_action()
            self.assertTrue(ok_again)
            self.assertEqual(read_text(original), 'archived')
            self.assertFalse(os.path.exists(current))
            self.assertEqual(window._undo_stack, [])
            warning_again.assert_not_called()

    def test_undo_move_retries_only_occupied_pair(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            free_original = os.path.join(root, 'free.txt')
            free_current = os.path.join(root, 'free-moved.txt')
            busy_original = os.path.join(root, 'busy.txt')
            busy_current = os.path.join(root, 'busy-moved.txt')
            with open(free_current, 'w', encoding='utf-8') as stream:
                stream.write('free')
            with open(busy_original, 'w', encoding='utf-8') as stream:
                stream.write('keep')
            with open(busy_current, 'w', encoding='utf-8') as stream:
                stream.write('moved')
            window = self._window()
            window._push_undo(main._make_undo_move([
                (free_original, free_current),
                (busy_original, busy_current),
            ], '归档到 old/'))
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                ok = window.undo_last_action()
            self.assertTrue(ok)
            self.assertEqual(read_text(free_original), 'free')
            self.assertFalse(os.path.exists(free_current))
            self.assertEqual(read_text(busy_original), 'keep')
            self.assertEqual(read_text(busy_current), 'moved')
            self.assertEqual(len(window._undo_stack), 1)
            self.assertEqual(window._undo_stack[0]['kind'], 'move')
            self.assertEqual(window._undo_stack[0]['pairs'], [(busy_original, busy_current)])
            warning.assert_called_once()

    def test_undo_create_retries_only_locked_path(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            gone = os.path.join(root, 'gone.txt')
            locked = os.path.join(root, 'locked.txt')
            with open(gone, 'w', encoding='utf-8') as stream:
                stream.write('gone')
            with open(locked, 'w', encoding='utf-8') as stream:
                stream.write('keep')

            def fake_backend(path):
                if os.path.basename(path) == 'locked.txt':
                    raise OSError('locked')
                os.remove(path)

            window = self._window()
            window._push_undo(main._make_undo_create([gone, locked], '粘贴副本'))
            with mock.patch.object(main, '_load_strict_recycle_backend', return_value=fake_backend):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    ok = window.undo_last_action()
            self.assertTrue(ok)
            self.assertFalse(os.path.exists(gone))
            self.assertEqual(read_text(locked), 'keep')
            self.assertEqual(len(window._undo_stack), 1)
            self.assertEqual(window._undo_stack[0]['kind'], 'create')
            self.assertEqual(window._undo_stack[0]['paths'], [locked])
            warning.assert_called_once()

    def test_undo_move_retries_only_pair_whose_rename_raises(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            good_original = os.path.join(root, 'good-orig.txt')
            good_current = os.path.join(root, 'good.txt')
            bad_original = os.path.join(root, 'bad-orig.txt')
            bad_current = os.path.join(root, 'bad.txt')
            with open(good_current, 'w', encoding='utf-8') as stream:
                stream.write('good')
            with open(bad_current, 'w', encoding='utf-8') as stream:
                stream.write('bad')
            window = self._window()
            window._push_undo(main._make_undo_move([
                (bad_original, bad_current),
                (good_original, good_current),
            ], '移动'))
            real_rename = os.rename

            def selective(src, dst):
                if os.path.basename(src) == 'bad.txt':
                    raise OSError('denied')
                return real_rename(src, dst)

            with mock.patch.object(main.os, 'rename', side_effect=selective):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    ok = window.undo_last_action()
            self.assertTrue(ok)
            self.assertEqual(read_text(good_original), 'good')
            self.assertFalse(os.path.exists(good_current))
            self.assertEqual(read_text(bad_current), 'bad')
            self.assertFalse(os.path.exists(bad_original))
            self.assertEqual(len(window._undo_stack), 1)
            self.assertEqual(window._undo_stack[0]['pairs'], [(bad_original, bad_current)])
            warning.assert_called_once()

    def test_undo_rename_drops_record_when_target_missing(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            original = os.path.join(root, 'a.txt')
            current = os.path.join(root, 'b.txt')
            window = self._window()
            window._push_undo(main._make_undo_rename(current, original, '重命名'))
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                ok = window.undo_last_action()
            self.assertFalse(ok)
            self.assertEqual(window._undo_stack, [])
            warning.assert_called_once()

    def test_undo_rename_drops_record_when_original_missing(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            current = os.path.join(root, 'b.txt')
            with open(current, 'w', encoding='utf-8') as stream:
                stream.write('stay')
            window = self._window()
            window._undo_stack = [{
                'kind': 'rename',
                'current': current,
                'original': '',
                'label': '重命名',
            }]
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                ok = window.undo_last_action()
            self.assertFalse(ok)
            self.assertEqual(read_text(current), 'stay')
            self.assertEqual(window._undo_stack, [])
            warning.assert_called_once()

    def test_undo_create_does_not_retry_missing_path(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            missing = os.path.join(root, 'missing.txt')
            locked = os.path.join(root, 'locked.txt')
            with open(locked, 'w', encoding='utf-8') as stream:
                stream.write('keep')

            def fake_backend(path):
                raise OSError('locked')

            window = self._window()
            window._push_undo(main._make_undo_create([missing, locked], '粘贴副本'))
            with mock.patch.object(main, '_load_strict_recycle_backend', return_value=fake_backend):
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    ok = window.undo_last_action()
            self.assertFalse(ok)
            self.assertFalse(os.path.exists(missing))
            self.assertEqual(read_text(locked), 'keep')
            self.assertEqual(len(window._undo_stack), 1)
            self.assertEqual(window._undo_stack[0]['paths'], [locked])
            warning.assert_called_once()

    def test_undo_empty_stack_does_not_raise(self):
        window = self._window()
        with mock.patch.object(main.QMessageBox, 'warning') as warning:
            ok = window.undo_last_action()
        self.assertFalse(ok)
        warning.assert_not_called()

    def test_paste_single_returns_unique_destination(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            source = os.path.join(root, 'a.txt')
            with open(source, 'w', encoding='utf-8') as stream:
                stream.write('x')
            window = self._window()
            first = window._paste_single(source, root)
            self.assertTrue(first.endswith('_副本1.txt') or os.path.basename(first).endswith('_副本1.txt'))
            self.assertTrue(os.path.exists(first))
            self.assertTrue(os.path.exists(source))


class FolderThreadErrorTests(unittest.TestCase):
    def test_deep_project_scan_avoids_recursion_limit(self):
        worker = main.FolderScanThread([], True, {})
        results = []
        def entries(path):
            if path.endswith('S100'):
                return []
            return ['sub'] if path.count(os.sep) < 1100 else ['S100']

        with mock.patch.object(main, '_is_reparse_point', return_value=False), \
                mock.patch.object(os.path, 'isdir', return_value=True), \
                mock.patch.object(os, 'listdir', side_effect=entries), \
                mock.patch.object(main, '_path_identity', side_effect=lambda path: path):
            worker._scan_directory('root', 'test', results, [])
        self.assertEqual([item[0] for item in results], [100])

    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def test_walk_error_does_not_also_emit_success(self):
        def failing_walk(root, onerror=None):
            if onerror:
                onerror(PermissionError("injected traversal failure"))
            return iter(())

        with mock.patch.object(main.os, 'walk', side_effect=failing_walk):
            stats = main.FolderStatsThread('IN_MEMORY_ONLY', 9)
            events = []
            stats.stats_ready.connect(lambda *args: events.append(('ready', args)))
            stats.stats_error.connect(lambda *args: events.append(('error', args)))
            stats.run()
        self.assertEqual([event[0] for event in events], ['error'])

        with mock.patch.object(main.os, 'walk', side_effect=failing_walk):
            search = main.FileSearchThread('IN_MEMORY_ONLY', 10, '', None, None)
            events = []
            search.search_ready.connect(lambda *args: events.append(('ready', args)))
            search.search_error.connect(lambda *args: events.append(('error', args)))
            search.run()
        self.assertEqual([event[0] for event in events], ['error'])

        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            with mock.patch.object(main.os, 'walk', side_effect=failing_walk):
                largest = main.FolderLargestFilesThread(root, 11)
                events = []
                largest.result_ready.connect(lambda *args: events.append(('ready', args)))
                largest.result_error.connect(lambda *args: events.append(('error', args)))
                largest.run()
            self.assertEqual([event[0] for event in events], ['error'])

    def test_missing_root_emits_error_for_stats(self):
        with tempfile.TemporaryDirectory() as root:
            missing = os.path.join(root, 'missing')
            thread = main.FolderStatsThread(missing, 7)
            events = []
            thread.stats_ready.connect(lambda *args: events.append(('ready', args)))
            thread.stats_error.connect(lambda *args: events.append(('error', args)))
            thread.run()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0][0], 'error')
            self.assertEqual(events[0][1][0], 7)

    def test_missing_root_emits_error_for_search(self):
        with tempfile.TemporaryDirectory() as root:
            missing = os.path.join(root, 'missing')
            thread = main.FileSearchThread(missing, 8, '', None, None)
            events = []
            thread.search_ready.connect(lambda *args: events.append(('ready', args)))
            thread.search_error.connect(lambda *args: events.append(('error', args)))
            thread.run()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0][0], 'error')
            self.assertEqual(events[0][1][0], 8)

    def test_missing_root_emits_error_for_largest_files(self):
        with tempfile.TemporaryDirectory() as root:
            missing = os.path.join(root, 'missing')
            thread = main.FolderLargestFilesThread(missing, 12)
            events = []
            thread.result_ready.connect(lambda *args: events.append(('ready', args)))
            thread.result_error.connect(lambda *args: events.append(('error', args)))
            thread.run()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0][0], 'error')
            self.assertEqual(events[0][1][0], 12)


class OldArchiveGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])

    def _window(self):
        class Stub(object):
            def _reset_preview(self):
                pass

            def statusBar(self):
                return SimpleNamespace(showMessage=lambda *args: None)

        stub = Stub()
        stub.archive_to_old_folder = main.MainWindow.archive_to_old_folder.__get__(stub)
        return stub

    def test_file_inside_old_is_skipped(self):
        with tempfile.TemporaryDirectory() as root:
            old_dir = os.path.join(root, 'old')
            os.makedirs(old_dir)
            path = os.path.join(old_dir, 'a.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('x')
            window = self._window()
            with mock.patch.object(main.QMessageBox, 'information') as info:
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    window.archive_to_old_folder([path])
            self.assertTrue(os.path.exists(path))
            self.assertFalse(os.path.isdir(os.path.join(old_dir, 'old')))
            info.assert_called_once()
            warning.assert_not_called()

    def test_directory_named_old_is_skipped(self):
        with tempfile.TemporaryDirectory() as root:
            old_dir = os.path.join(root, 'old')
            os.makedirs(old_dir)
            window = self._window()
            with mock.patch.object(main.QMessageBox, 'information') as info:
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    window.archive_to_old_folder([old_dir])
            self.assertTrue(os.path.isdir(old_dir))
            self.assertFalse(os.path.isdir(os.path.join(old_dir, 'old')))
            info.assert_called_once()
            warning.assert_not_called()

    def test_normal_file_is_archived(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'a.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('x')
            window = self._window()
            with mock.patch.object(main.QMessageBox, 'information') as info:
                with mock.patch.object(main.QMessageBox, 'warning') as warning:
                    window.archive_to_old_folder([path])
            self.assertTrue(os.path.exists(os.path.join(root, 'old', 'a.txt')))
            self.assertFalse(os.path.exists(path))
            info.assert_not_called()
            warning.assert_not_called()


    def test_old_name_collision_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'a.txt')
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('new')
            old_dir = os.path.join(root, 'old')
            os.makedirs(old_dir)
            existing = os.path.join(old_dir, 'a.txt')
            with open(existing, 'w', encoding='utf-8') as stream:
                stream.write('old')
            window = self._window()
            with mock.patch.object(main.QMessageBox, 'warning') as warning:
                window.archive_to_old_folder([path])
            self.assertEqual(read_text(existing), 'old')
            self.assertEqual(read_text(os.path.join(old_dir, 'a_1.txt')), 'new')
            warning.assert_not_called()

class ClipboardPrecedenceTests(unittest.TestCase):
    def test_non_local_url_ignores_stale_internal_paths(self):
        with tempfile.TemporaryDirectory() as root:
            internal = os.path.join(root, 'internal.txt')
            with open(internal, 'w', encoding='utf-8') as stream:
                stream.write('x')
            mime_data = SimpleNamespace(
                hasUrls=lambda: True,
                urls=lambda: [main.QUrl('https://example.invalid/page')],
            )
            clipboard = SimpleNamespace(mimeData=lambda: mime_data)
            window = SimpleNamespace(clipboard_paths=[internal], clipboard_path=internal)
            with mock.patch.object(main.QApplication, 'clipboard', return_value=clipboard):
                sources = main.MainWindow._get_clipboard_source_paths(window)
            self.assertEqual(sources, [])


class UserFlowRegressionTests(unittest.TestCase):
    def test_splitter_rejects_oversized_values(self):
        window = SimpleNamespace(splitter_sizes=[2 ** 40, 1], splitter=mock.Mock())
        main.MainWindow._restore_splitter_sizes(window)
        window.splitter.setSizes.assert_not_called()

    def test_hidden_tree_and_foreign_selection_cannot_target_files(self):
        with tempfile.TemporaryDirectory() as root:
            previous = os.path.join(root, 'S100')
            current = os.path.join(root, 'S200')
            os.mkdir(previous)
            os.mkdir(current)
            window = SimpleNamespace(current_folder=current, file_tree=mock.Mock(),
                                     file_model=mock.Mock(), paste_copy=mock.Mock(), move_to_recycle=mock.Mock())
            for name in ('_get_selected_file_paths', '_get_primary_selected_file_path'):
                setattr(window, name, getattr(main.MainWindow, name).__get__(window))
            window.file_tree.selectionModel().selectedRows.return_value = [mock.Mock()]
            window.file_model.filePath.return_value = previous
            window.file_tree.isHidden.return_value = False
            self.assertIsNone(window._get_primary_selected_file_path())
            main.MainWindow._edit_move_to_recycle(window)
            window.move_to_recycle.assert_not_called()
            main.MainWindow.paste_to_selected_target(window)
            window.paste_copy.assert_called_once_with(current)
            window.file_tree.isHidden.return_value = True
            window.file_model.filePath.return_value = os.path.join(current, 'file')
            self.assertFalse(main.MainWindow.paste_to_selected_target(window))
            self.assertIsNone(window._get_primary_selected_file_path())

    def test_closing_search_invalidates_queued_results(self):
        window = SimpleNamespace(_search_token=42, search_results_list=mock.Mock(),
                                 search_status_label=mock.Mock(), search_results_panel=mock.Mock(),
                                 file_tree=mock.Mock())
        main.MainWindow._close_search_results(window)
        main.MainWindow._on_search_error(window, 42, 'stale')
        window.search_status_label.setText.assert_called_once_with('')

    def test_quick_access_save_failure_leaves_previous_items(self):
        original = [('old', 'old folder', False)]
        window = SimpleNamespace(quick_access_paths=original, settings=[], include_subfolders=False,
                                 save_settings_to_file=mock.Mock(return_value=False),
                                 _refresh_quick_access_toolbar=mock.Mock())
        dialog = mock.Mock()
        dialog.exec_.return_value = True
        dialog.get_settings.return_value = [('new', 'new folder', False)]
        with mock.patch.object(main, 'QuickAccessSettingsDialog', return_value=dialog):
            with mock.patch.object(main.QMessageBox, 'information') as success:
                main.MainWindow.show_quick_access_settings_dialog(window)
        self.assertIs(window.quick_access_paths, original)
        window._refresh_quick_access_toolbar.assert_not_called()
        success.assert_not_called()

    def test_cancel_restore_does_not_drop_offline_hidden_projects(self):
        window = SimpleNamespace(hidden_folders=['offline folder'], save_settings_to_file=mock.Mock())
        with mock.patch.object(main.QInputDialog, 'getItem', return_value=('', False)) as choose:
            main.MainWindow.show_restore_hidden_projects_dialog(window)
        self.assertEqual(window.hidden_folders, ['offline folder'])
        choose.assert_called_once()
        window.save_settings_to_file.assert_not_called()

    def test_archive_preview_lists_entries_in_background_worker(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'preview.zip')
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('éé.txt', 'hello')
                archive.writestr('second.txt', 'bye')
            worker = main.ArchivePreviewThread(path, None, None)
            results = []
            worker.preview_ready.connect(results.append)
            with mock.patch.object(main, 'PREVIEW_ARCHIVE_MAX_ENTRIES', 1):
                worker.run()
            self.assertIn('éé.txt', results[0])
            self.assertIn('仅列出前 1 项', results[0])
            self.assertNotIn('second.txt', results[0])

    def test_old_video_worker_cannot_clear_the_current_preview(self):
        new_worker = mock.Mock()
        window = SimpleNamespace(_video_thumb_thread=new_worker, current_video_path='video.mp4',
                                 sender=mock.Mock(return_value=mock.Mock()), _safe_stop_thread=mock.Mock())
        main.MainWindow._on_video_frames_ready(window, 'video.mp4', [])
        self.assertIs(window._video_thumb_thread, new_worker)
        window._safe_stop_thread.assert_not_called()


class DocumentationConsistencyTests(unittest.TestCase):
    def test_help_headings_are_sequential_and_unique(self):
        source = read_text(os.path.abspath(main.__file__))
        headings = re.findall(r'<h3[^>]*>([^<]+)</h3>', source)
        section_headings = [heading for heading in headings if '、' in heading]
        prefixes = [heading.split('、', 1)[0] for heading in section_headings]
        self.assertEqual(
            prefixes,
            ['一', '二', '三', '四', '五', '六', '七', '八',
             '九', '十', '十一', '十二', '十三', '十四'],
        )

    def test_readme_regex_contract_matches_one_group_support(self):
        project_root = os.path.dirname(os.path.abspath(main.__file__))
        readme = read_text(os.path.join(project_root, 'README.md'))
        self.assertIn('至少提供 1 个捕获组', readme)
        ok, error = main._validate_project_regex(r'^S(\d{3,4})$')
        self.assertTrue(ok, error)

    def test_pdf_help_does_not_claim_pagination(self):
        source = read_text(os.path.abspath(main.__file__))
        self.assertIn('预览前 3 页文本', source)
        self.assertNotIn('多页预览，可翻页查看', source)

    def test_reserved_names_include_com_lpt_and_exclude_clock(self):
        self.assertIn('COM1', main._WINDOWS_RESERVED_NAMES)
        self.assertIn('LPT9', main._WINDOWS_RESERVED_NAMES)
        self.assertNotIn('CLOCK$', main._WINDOWS_RESERVED_NAMES)
        self.assertIsNone(main._validate_windows_filename('CLOCK$'))
        self.assertIsNotNone(main._validate_windows_filename('CON'))

class UpdateModeTests(unittest.TestCase):
    def test_parse_update_arguments(self):
        args = main._parse_update_arguments([
            '--apply-update',
            '--target', r'C:\app\SeavoExplorer.exe',
            '--pid', '123',
            '--sha256', 'ABC',
            '--no-relaunch',
            '--silent',
        ])
        self.assertTrue(args.apply_update)
        self.assertEqual(args.target, r'C:\app\SeavoExplorer.exe')
        self.assertEqual(args.pid, 123)
        self.assertEqual(args.sha256, 'ABC')
        self.assertTrue(args.no_relaunch)
        self.assertTrue(args.silent)

    def test_non_update_arguments_do_not_enter_update_mode(self):
        args = main._parse_update_arguments(['--foo'])
        self.assertFalse(args.apply_update)
        self.assertIsNone(main._run_update_mode(['--foo']))

    def test_update_mode_rejects_source_runtime(self):
        with mock.patch.object(main.sys, 'frozen', False, create=True):
            self.assertEqual(
                main._run_update_mode([
                    '--apply-update', '--target', 'target.exe', '--silent'
                ]),
                1,
            )

    def test_wait_for_process_exit_returns_after_exit(self):
        process = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(0.5)']
        )
        try:
            self.assertTrue(main._wait_for_process_exit(process.pid, 5))
        finally:
            process.wait(timeout=5)

    def test_replace_executable_with_backup(self):
        with tempfile.TemporaryDirectory() as root:
            target = os.path.join(root, 'target.exe')
            source = os.path.join(root, 'source.exe')
            with open(target, 'wb') as stream:
                stream.write(b'OLD')
            with open(source, 'wb') as stream:
                stream.write(b'NEW')
            ok, error = main._replace_executable(target, source)
            self.assertTrue(ok, error)
            with open(target, 'rb') as stream:
                self.assertEqual(stream.read(), b'NEW')
            backups = [name for name in os.listdir(root) if '.old' in name]
            self.assertEqual(len(backups), 1)
            with open(os.path.join(root, backups[0]), 'rb') as stream:
                self.assertEqual(stream.read(), b'OLD')

    def test_replace_executable_preserves_backup_if_rollback_fails(self):
        with tempfile.TemporaryDirectory() as root:
            target = os.path.join(root, 'target.exe')
            source = os.path.join(root, 'source.exe')
            with open(target, 'wb') as stream:
                stream.write(b'OLD')
            with open(source, 'wb') as stream:
                stream.write(b'NEW')
            real_replace = main.os.replace
            calls = []

            def flaky_replace(src, dst):
                calls.append((os.path.basename(src), os.path.basename(dst)))
                if src == target:
                    return real_replace(src, dst)
                if dst == target and os.path.basename(src).startswith(".SeavoExplorer-update-"):
                    raise PermissionError("injected install failure")
                if dst == target and src.endswith(".old"):
                    raise PermissionError("injected rollback failure")
                return real_replace(src, dst)

            with mock.patch.object(main.sys, 'platform', 'linux'):
                with mock.patch.object(main.os, 'replace', side_effect=flaky_replace):
                    ok, error = main._replace_executable(target, source, retries=2)
            backup = target + ".old"
            self.assertFalse(ok, error)
            self.assertFalse(os.path.exists(target))
            self.assertTrue(os.path.isfile(backup))
            with open(backup, "rb") as stream:
                self.assertEqual(stream.read(), b'OLD')
            self.assertEqual(len(calls), 3)
            self.assertTrue(any(name.startswith(".SeavoExplorer-update-") for name in os.listdir(root)))

    def test_replace_executable_rejects_same_path(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'same.exe')
            with open(path, 'wb') as stream:
                stream.write(b'X')
            ok, error = main._replace_executable(path, path)
            self.assertFalse(ok)
            self.assertIn('相同', error)

    def test_can_update_in_place_false_for_source_mode(self):
        window = SimpleNamespace()
        with mock.patch.object(main.sys, 'frozen', False, create=True):
            can_update, reason = main.MainWindow._can_update_in_place(window)
        self.assertFalse(can_update)
        self.assertIn('源码', reason)


class EditMenuTests(unittest.TestCase):
    def _source(self):
        return read_text(os.path.abspath(main.__file__))

    def _function(self, name):
        source = self._source()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                segment = ast.get_source_segment(source, node)
                self.assertIsNotNone(segment)
                return segment
        self.fail(name)

    def test_edit_menu_sits_between_file_and_settings(self):
        create = self._function("create_menu")
        labels = re.findall(r"addMenu\('([^']+)'\)", create)
        self.assertEqual(labels, ["文件", "编辑", "设置", "帮助"])
        file_part, rest = create.split("addMenu('编辑')", 1)
        edit_part, _settings = rest.split("addMenu('设置')", 1)
        self.assertNotIn("undo_action", file_part)
        self.assertNotIn("快捷键", create)
        self.assertIn("self.undo_action", edit_part)
        self.assertIn("QAction('刷新', self)", create)
        self.assertIn("QKeySequence(Qt.Key_F5)", create)
        self.assertIn("QAction('复制', self)", create)
        self.assertIn("QKeySequence.Copy", create)
        self.assertIn("QAction('复制完整路径', self)", create)
        self.assertIn("QAction('复制相对路径', self)", create)
        self.assertIn("QKeySequence.Paste", create)
        self.assertIn("QKeySequence(Qt.Key_F2)", create)
        self.assertIn("QKeySequence(Qt.Key_Delete)", create)

    def test_file_tree_context_menu_drops_path_copy_labels(self):
        menu = self._function("on_file_tree_context_menu")
        self.assertNotIn("复制完整路径", menu)
        self.assertNotIn("复制相对路径", menu)
        self.assertNotIn("setShortcut", menu)
        self.assertNotIn("快捷键", menu)
        self.assertIn("menu.addAction('复制')", menu)
        folder_menu = self._function("_show_folder_context_menu")
        self.assertIn("复制路径", folder_menu)

    def test_help_and_readme_point_path_copy_at_edit_menu(self):
        source = self._source()
        self.assertIn("只在菜单 <b>编辑</b> 中，右键菜单不再显示", source)
        self.assertNotIn("<b>复制</b>、<b>复制完整路径</b>、<b>复制相对路径</b>", source)
        self.assertNotIn("快捷键F5", source)
        readme = read_text(os.path.join(os.path.dirname(os.path.abspath(main.__file__)), "README.md"))
        self.assertIn("复制完整路径、相对路径在菜单「编辑」中", readme)
        self.assertIn("入口在菜单「编辑」", readme)

class ReviewFixTests(unittest.TestCase):
    def test_nested_small_repeats_are_rejected(self):
        ok, error = main._validate_project_regex(r'^S((?:0|00){1,8}){1,8}$')
        self.assertFalse(ok)
        self.assertIn('回溯', error)
        ok, error = main._validate_project_regex(r'^S(\d{1,2}){2,10}$')
        self.assertTrue(ok, error)

    def test_verbose_flag_is_rejected(self):
        ok, error = main._validate_project_regex(r'(?x)^S(\d+) (\d+)$')
        self.assertFalse(ok)
        self.assertIn('回溯', error)

    def test_proxy_list_keeps_the_first_value(self):
        proxies = main._parse_proxy_list('http=127.0.0.1:1;http=127.0.0.1:2')
        self.assertEqual(proxies['http'], 'http://127.0.0.1:1')

    def test_all_proxy_fills_https(self):
        with mock.patch.object(main.urllib.request, 'getproxies_environment', return_value={'all': 'http://127.0.0.1:9'}):
            with mock.patch.object(main.sys, 'platform', 'linux'):
                proxies = main._get_proxy_map_for_url('https://example.invalid/update')
        self.assertEqual(proxies.get('https'), 'http://127.0.0.1:9')

    def test_descendant_match_ignores_case(self):
        self.assertTrue(main._path_is_strict_descendant(r'C:\Foo\Bar', r'c:\foo'))
        self.assertFalse(main._path_is_strict_descendant(r'c:\foo', r'C:\Foo\Bar'))

    def test_zero_inode_still_identifies_the_file(self):
        class FakeStat(object):
            st_ino = 0
            st_dev = 7
            st_size = 11
            st_mtime_ns = 13
            st_ctime_ns = 17

        with mock.patch.object(main.os, 'lstat', return_value=FakeStat()):
            identity = main._object_identity(r'C:\project\a.txt')
        self.assertEqual(identity[0], 'stat')
        self.assertEqual(identity[1:], (7, 11, 13, 17 if sys.platform == 'win32' else None))

    def test_7z_split_path_line_is_rejected(self):
        output = 'Header\n----------\nPath = a\n..\\evil.txt\nSize = 1'
        with self.assertRaises(main.ArchiveSafetyError):
            main._parse_7z_slt_output(output)

    def test_7z_preview_cap_stops_without_error(self):
        output = (
            'Header\n----------\nPath = a.txt\nSize = 1\n\n'
            'Path = b.txt\nSize = 1\n'
        )
        entries = main._parse_7z_slt_output(output, max_entries=1)
        self.assertEqual([item['name'] for item in entries], ['a.txt'])
        self.assertTrue(entries.truncated)

    def test_ftp_redirect_is_rejected(self):
        handler = main._HttpHttpsRedirectHandler()
        request = main.urllib.request.Request('https://example.invalid/file')
        with self.assertRaises(ValueError):
            handler.redirect_request(request, None, 302, 'Found', {}, 'ftp://example.invalid/file')


if __name__ == '__main__':
    unittest.main()
