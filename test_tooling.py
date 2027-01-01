"""构建与发布辅助链路的无网络、无打包单元测试。"""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest import mock

import build_support
import make_ico
import release


TEST_TMP_ROOT = r'D:\tmp' if os.path.isdir(r'D:\tmp') else None

UNSIGNED_SIGNATURE = {
    'status': 'NotSigned',
    'subject': '',
    'thumbprint': '',
    'self_signed': False,
    'timestamp_subject': '',
}


@contextmanager
def release_manifest_fixture():
    with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
        dist = os.path.join(root, 'dist')
        os.makedirs(dist)
        artifact = os.path.join(dist, 'SeavoExplorer.exe')
        checksum = os.path.join(dist, 'SeavoExplorer.exe.sha256')
        manifest_path = os.path.join(dist, 'SeavoExplorer.build.json')
        with open(artifact, 'wb') as stream:
            stream.write(b'fixture-exe')
        digest = build_support.file_sha256(artifact)
        with open(checksum, 'w', encoding='ascii', newline='\n') as stream:
            stream.write('{}  SeavoExplorer.exe\n'.format(digest))

        checks = {name: True for name in build_support.RELEASE_REQUIRED_CHECKS}
        manifest = {
            'schema_version': 1,
            'application': {'name': 'SeavoExplorer', 'version': '0.5.0'},
            'build': {'type': 'onefile', 'spec': 'main.spec'},
            'source': {
                'commit': 'a' * 40,
                'branch': 'main',
                'dirty': False,
                'origin': 'https://github.com/fengbujue0104/seavoexplorer',
            },
            'environment': {
                'python': build_support.VERIFIED_PYTHON,
                'architecture': build_support.VERIFIED_ARCHITECTURE,
                'path_sanitized': True,
                'strict_environment': True,
                'distributions': {'Pinned': '1.0'},
            },
            'inputs_sha256': {'input.txt': 'B' * 64},
            'checks': checks,
            'binary_source_audit': {'external_binary_count': 0},
            'artifact': {
                'kind': 'file',
                'path': 'dist/SeavoExplorer.exe',
                'name': 'SeavoExplorer.exe',
                'size': os.path.getsize(artifact),
                'sha256': digest,
                'checksum_file': 'dist/SeavoExplorer.exe.sha256',
            },
        }
        with open(manifest_path, 'w', encoding='utf-8') as stream:
            json.dump(manifest, stream)

        targets = {
            'onefile': {
                'kind': 'file',
                'artifact': os.path.join('dist', 'SeavoExplorer.exe'),
                'entrypoint': os.path.join('dist', 'SeavoExplorer.exe'),
                'checksum': os.path.join('dist', 'SeavoExplorer.exe.sha256'),
                'manifest': os.path.join('dist', 'SeavoExplorer.build.json'),
            }
        }
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(build_support, 'ROOT_DIR', root))
            stack.enter_context(mock.patch.object(build_support, 'BUILD_TARGETS', targets))
            stack.enter_context(mock.patch.object(
                build_support,
                '_exact_build_requirements',
                return_value={'Pinned': '1.0'},
            ))
            stack.enter_context(mock.patch.object(
                build_support,
                '_input_hashes',
                return_value={'input.txt': 'B' * 64},
            ))
            stack.enter_context(mock.patch.object(
                build_support,
                'signature_info',
                return_value=UNSIGNED_SIGNATURE,
            ))
            yield {
                'root': root,
                'artifact': artifact,
                'checksum': checksum,
                'manifest_path': manifest_path,
                'manifest': manifest,
                'targets': targets,
            }


class VersionParsingTests(unittest.TestCase):
    def test_current_versions_are_consistent(self):
        version = build_support.validate_version_consistency()
        self.assertRegex(version, r'^\d+\.\d+\.\d+$')

    def test_app_version_requires_one_literal_assignment(self):
        self.assertEqual(
            build_support._app_version_from_source("APP_VERSION = '1.2.3'"),
            '1.2.3',
        )
        invalid_sources = (
            '',
            "APP_VERSION = '1.2.3'\nAPP_VERSION = '1.2.4'",
            "APP_VERSION = '.'.join(('1', '2', '3'))",
            "APP_VERSION = '1.2'",
        )
        for source in invalid_sources:
            with self.subTest(source=source), self.assertRaises(build_support.BuildError):
                build_support._app_version_from_source(source)

    def test_project_version_parser_stays_inside_project_section(self):
        text = '[project]\nname = "x"\n[tool.demo]\nversion = "9.9.9"\n'
        with self.assertRaises(build_support.BuildError):
            build_support._project_version_from_toml(text)
        self.assertEqual(
            build_support._project_version_from_toml(
                '[project]\nversion = "1.2.3"\n[tool.demo]\nversion = "9.9.9"\n'
            ),
            '1.2.3',
        )

    def test_pe_version_components_are_bounded(self):
        self.assertEqual(build_support._four_part_version('65535.0.1'), (65535, 0, 1, 0))
        with self.assertRaises(build_support.BuildError):
            build_support._four_part_version('65536.0.0')

    def test_release_version_normalization(self):
        self.assertEqual(release.normalize_version(' 0.6.0 '), 'v0.6.0')
        self.assertEqual(release.normalize_version('v0.6.0'), 'v0.6.0')
        for value in ('', '0.6', '0.6.0.1', 'v0.6.0-rc1', 'v$(calc)'):
            with self.subTest(value=value), self.assertRaises(release.ReleaseError):
                release.normalize_version(value)


class PathAndHashTests(unittest.TestCase):
    def test_file_sha256_known_vectors(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'data.bin')
            with open(path, 'wb') as stream:
                stream.write(b'')
            self.assertEqual(
                build_support.file_sha256(path),
                'E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855',
            )
            with open(path, 'wb') as stream:
                stream.write(b'abc')
            self.assertEqual(
                build_support.file_sha256(path),
                'BA7816BF8F01CFEA414140DE5DAE2223B00361A396177A9CB410FF61F20015AD',
            )

    def test_binary_audit_rejects_relative_external_and_malformed_sources(self):
        allowed = os.path.join(build_support.ROOT_DIR, 'inside.dll')
        self.assertEqual(
            build_support.audit_binary_entries([('inside.dll', allowed, 'BINARY')]),
            1,
        )
        invalid_entries = (
            [('evil.dll', '..\\outside\\evil.dll', 'BINARY')],
            [('evil.dll', os.path.abspath(r'D:\outside\evil.dll'), 'BINARY')],
            [('evil.dll', allowed, 'DATA')],
            [('broken', allowed)],
        )
        for entries in invalid_entries:
            with self.subTest(entries=entries), self.assertRaises(build_support.BuildError):
                build_support.audit_binary_entries(entries)

    def test_manifest_remote_sanitizer_never_keeps_credentials_or_local_paths(self):
        self.assertEqual(
            build_support._sanitize_remote_for_manifest(
                'https://token@example.com/Owner/Repo.git'
            ),
            'https://example.com/Owner/Repo',
        )
        self.assertEqual(
            build_support._sanitize_remote_for_manifest('git@github.com:Owner/Repo.git'),
            'ssh://github.com/Owner/Repo',
        )
        self.assertIsNone(build_support._sanitize_remote_for_manifest(r'D:\private\repo'))

    def test_onedir_checksum_covers_every_payload_file(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            dist = os.path.join(root, 'dist', 'SeavoExplorer')
            internal = os.path.join(dist, '_internal')
            os.makedirs(internal)
            with open(os.path.join(dist, 'SeavoExplorer.exe'), 'wb') as stream:
                stream.write(b'exe')
            with open(os.path.join(internal, 'library.dll'), 'wb') as stream:
                stream.write(b'dll')
            target = {
                'kind': 'directory',
                'artifact': os.path.join('dist', 'SeavoExplorer'),
                'entrypoint': os.path.join('dist', 'SeavoExplorer', 'SeavoExplorer.exe'),
                'checksum': os.path.join(
                    'dist', 'SeavoExplorer', 'SeavoExplorer.directory.sha256'
                ),
                'manifest': os.path.join(
                    'dist', 'SeavoExplorer', 'SeavoExplorer.build.json'
                ),
            }
            with mock.patch.object(build_support, 'ROOT_DIR', root):
                artifact = build_support._write_checksum_and_describe_artifact(target)
            self.assertEqual(artifact['kind'], 'directory')
            self.assertEqual(artifact['file_count'], 2)
            self.assertEqual(artifact['size'], 6)
            with open(os.path.join(root, target['checksum']), encoding='utf-8') as stream:
                checksum_text = stream.read()
            self.assertIn('SeavoExplorer.exe', checksum_text)
            self.assertIn('_internal/library.dll', checksum_text)

    def test_make_ico_fallback_does_not_require_png(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(make_ico, 'SRC_PNG', 'missing-source.png'))
            stack.enter_context(mock.patch.object(
                make_ico,
                'ICO_PATH',
                os.path.join(build_support.ROOT_DIR, 'favicon.ico'),
            ))
            image, source, size = make_ico.load_source()
        try:
            self.assertTrue(source.endswith('favicon.ico'))
            self.assertEqual(size, (256, 256))
            self.assertEqual(image.mode, 'RGBA')
        finally:
            image.close()

    def test_strict_environment_rejects_extra_distributions(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                build_support,
                '_isolated_venv_status',
                return_value=(True, ''),
            ))
            stack.enter_context(mock.patch.object(
                build_support,
                '_exact_build_requirements',
                return_value={'Pinned': '1.0'},
            ))
            stack.enter_context(mock.patch.object(
                build_support,
                'installed_distribution_versions',
                return_value={'Pinned': '1.0', 'Unexpected': '2.0', 'pip': '24.3.1'},
            ))
            stack.enter_context(mock.patch.object(
                build_support.platform,
                'python_version',
                return_value=build_support.VERIFIED_PYTHON,
            ))
            stack.enter_context(mock.patch.object(
                build_support.platform,
                'architecture',
                return_value=(build_support.VERIFIED_ARCHITECTURE, ''),
            ))
            with self.assertRaises(build_support.BuildError):
                build_support.verify_build_environment(strict=True)

    def test_subprocess_environment_scrubs_python_and_qt_injection(self):
        injected = {
            'PATH': r'D:\untrusted',
            'PYTHONPATH': r'D:\untrusted\python',
            'PYTHONHOME': r'D:\untrusted\home',
            'QT_PLUGIN_PATH': r'D:\untrusted\qt',
            'QML2_IMPORT_PATH': r'D:\untrusted\qml',
        }
        with mock.patch.dict(os.environ, injected, clear=False):
            with mock.patch.object(build_support.sys, 'platform', 'win32'):
                with mock.patch.object(
                    build_support,
                    'sanitized_windows_path',
                    return_value=r'C:\python-safe',
                ):
                    with mock.patch.object(
                        build_support,
                        'sanitized_windows_runtime_path',
                        return_value=r'C:\windows-safe',
                    ):
                        environment = build_support.build_subprocess_environment('onedir')
                        runtime_environment = build_support.runtime_subprocess_environment()
        self.assertEqual(environment['PATH'], r'C:\python-safe')
        self.assertEqual(runtime_environment['PATH'], r'C:\windows-safe')
        self.assertEqual(environment['SEAVO_BUILD_MODE'], 'onedir')
        self.assertEqual(environment['PYTHONNOUSERSITE'], '1')
        self.assertEqual(environment['PYTHONUTF8'], '1')
        for name in ('PYTHONPATH', 'PYTHONHOME', 'QT_PLUGIN_PATH', 'QML2_IMPORT_PATH'):
            self.assertNotIn(name, environment)

        smoke_process = mock.Mock()
        smoke_process.pid = 1234
        smoke_process.poll.return_value = None
        cleanup_result = SimpleNamespace(returncode=0)
        smoke_root = os.path.join(build_support.ROOT_DIR, 'build')
        smoke_directory = os.path.join(smoke_root, 'seavo-build-smoke-test')
        with mock.patch.object(build_support.sys, 'platform', 'win32'):
            with mock.patch.object(build_support.os.path, 'isfile', return_value=True):
                with mock.patch.object(build_support, '_is_smoke_directory', return_value=True):
                    with mock.patch.object(
                        build_support.subprocess,
                        'run',
                        return_value=cleanup_result,
                    ) as run_cleanup:
                        build_support._stop_smoke_process(
                            smoke_process,
                            smoke_directory,
                            smoke_root,
                        )
        cleanup_command = run_cleanup.call_args.args[0]
        self.assertTrue(cleanup_command[0].casefold().endswith('powershell.exe'))
        self.assertIn('Get-SmokeProcesses', cleanup_command[-1])
        self.assertEqual(
            run_cleanup.call_args.kwargs['env']['SEAVO_SMOKE_ROOT'],
            smoke_directory,
        )
        smoke_process.wait.assert_called_once_with(timeout=10)

    def test_onedir_checksum_rejects_directory_links_and_walk_errors(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            linked_directory = os.path.join(root, 'linked')
            os.makedirs(linked_directory)
            original_islink = os.path.islink

            def simulated_islink(path):
                return path == linked_directory or original_islink(path)

            with mock.patch.object(os.path, 'islink', side_effect=simulated_islink):
                with self.assertRaises(build_support.BuildError):
                    build_support._directory_payload_records(root, ())

            excluded_link = os.path.join(root, 'excluded-link')
            with open(excluded_link, 'wb') as stream:
                stream.write(b'link target')
            with mock.patch.object(
                os.path,
                'islink',
                side_effect=lambda path: path == excluded_link,
            ):
                with self.assertRaises(build_support.BuildError):
                    build_support._directory_payload_records(root, (excluded_link,))

        walk_error = OSError('access denied')

        def failing_walk(_directory, onerror=None, followlinks=False):
            self.assertFalse(followlinks)
            onerror(walk_error)
            return iter(())

        with mock.patch.object(build_support.os, 'walk', side_effect=failing_walk):
            with self.assertRaises(build_support.BuildError):
                build_support._directory_payload_records('missing', ())


class ManifestValidationTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {'SEAVO_REQUIRE_SIGNING': '0'}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_valid_manifest_is_accepted(self):
        with release_manifest_fixture() as fixture:
            manifest = build_support.validate_release_artifacts(
                '0.5.0', 'a' * 40, require_clean=True
            )
            self.assertEqual(manifest['artifact']['sha256'], fixture['manifest']['artifact']['sha256'])

    def test_diagnostic_or_tampered_manifest_is_rejected(self):
        mutations = (
            lambda manifest: manifest['checks'].__setitem__('isolated_exe_smoke', None),
            lambda manifest: manifest['environment'].__setitem__('strict_environment', False),
            lambda manifest: manifest['inputs_sha256'].__setitem__('input.txt', '0' * 64),
            lambda manifest: manifest['artifact'].__setitem__('path', 'other.exe'),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate), release_manifest_fixture() as fixture:
                mutate(fixture['manifest'])
                with open(fixture['manifest_path'], 'w', encoding='utf-8') as stream:
                    json.dump(fixture['manifest'], stream)
                with self.assertRaises(build_support.BuildError):
                    build_support.validate_release_artifacts('0.5.0', 'a' * 40)

    def test_invalid_json_shapes_and_checksum_fail_closed(self):
        with release_manifest_fixture() as fixture:
            with open(fixture['manifest_path'], 'w', encoding='utf-8') as stream:
                json.dump([], stream)
            with self.assertRaises(build_support.BuildError):
                build_support.validate_release_artifacts('0.5.0', 'a' * 40)
        with release_manifest_fixture() as fixture:
            with open(fixture['checksum'], 'w', encoding='ascii') as stream:
                stream.write('')
            with self.assertRaises(build_support.BuildError):
                build_support.validate_release_artifacts('0.5.0', 'a' * 40)
        with release_manifest_fixture() as fixture:
            digest = fixture['manifest']['artifact']['sha256']
            with open(fixture['checksum'], 'w', encoding='ascii') as stream:
                stream.write('{}  wrong.exe\n'.format(digest))
            with self.assertRaises(build_support.BuildError):
                build_support.validate_release_artifacts('0.5.0', 'a' * 40)


class ReleaseStateTests(unittest.TestCase):
    def test_origin_allowlist_rejects_http_credentials_and_lookalikes(self):
        valid = (
            'https://github.com/FengBujue0104/SeavoExplorer.git',
            'git@github.com:FengBujue0104/SeavoExplorer.git',
            'ssh://git@github.com/FengBujue0104/SeavoExplorer.git',
        )
        invalid = (
            'http://github.com/FengBujue0104/SeavoExplorer.git',
            'https://token@github.com/FengBujue0104/SeavoExplorer.git',
            'https://github.com.evil/FengBujue0104/SeavoExplorer.git',
            'https://github.com/other/SeavoExplorer.git',
            'ssh://root@github.com/FengBujue0104/SeavoExplorer.git',
            '',
        )
        for value in valid:
            with self.subTest(value=value):
                self.assertTrue(release._origin_matches_repository(value))
        for value in invalid:
            with self.subTest(value=value):
                self.assertFalse(release._origin_matches_repository(value))

    def test_remote_tag_parser_distinguishes_annotated_and_lightweight(self):
        tag = 'v1.2.3'
        direct = '1' * 40
        commit = '2' * 40
        lightweight = release._parse_remote_tag_state(
            '{}\trefs/tags/{}\n'.format(direct, tag), tag
        )
        self.assertFalse(lightweight['annotated'])
        annotated = release._parse_remote_tag_state(
            '{}\trefs/tags/{}^{{}}\n{}\trefs/tags/{}\n'.format(
                commit, tag, direct, tag
            ),
            tag,
        )
        self.assertTrue(annotated['annotated'])
        self.assertEqual(annotated['object_id'], direct)
        self.assertEqual(annotated['commit'], commit)
        self.assertIsNone(release._parse_remote_tag_state('', tag))

        partial = {'local': annotated, 'remote': annotated, 'release': None}
        tag_message = 'SeavoExplorer.exe SHA-256: {}'.format('A' * 64)
        with mock.patch.object(release, 'git_output', return_value=tag_message):
            with mock.patch.object(release, '_remote_tag_state', return_value=annotated):
                object_id = release._create_or_reuse_tag(
                    tag,
                    commit,
                    'A' * 64,
                    partial,
                )
        self.assertEqual(object_id, direct)

    def test_resume_requires_existing_partial_state(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(release, '_local_tag_state', return_value=None))
            stack.enter_context(mock.patch.object(release, '_remote_tag_state', return_value=None))
            stack.enter_context(mock.patch.object(release, '_release_state', return_value=None))
            with self.assertRaises(release.ReleaseError):
                release._check_partial_state('v1.2.3', 'a' * 40, resume=True)

    def test_remote_asset_requires_digest_and_rejects_mismatch(self):
        expected = {'name': 'x.bin', 'size': 3, 'sha256': build_support.file_sha256(__file__)}
        # Use a stable synthetic expectation for the pure comparison.
        expected['sha256'] = 'A' * 64
        self.assertFalse(release._strict_remote_asset({'name': 'x.bin', 'size': 3}, expected))
        with self.assertRaises(release.ReleaseError):
            release._strict_remote_asset(
                {'name': 'x.bin', 'size': 3, 'digest': 'sha256:' + 'b' * 64},
                expected,
            )

    def test_snapshot_verification_detects_local_and_source_replacement(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as root:
            path = os.path.join(root, 'asset.bin')
            with open(path, 'wb') as stream:
                stream.write(b'first')
            expected = {
                'asset.bin': {
                    'name': 'asset.bin',
                    'path': path,
                    'size': os.path.getsize(path),
                    'sha256': build_support.file_sha256(path),
                }
            }
            release._verify_snapshot_assets(expected)
            with open(path, 'wb') as stream:
                stream.write(b'other')
            with self.assertRaises(release.ReleaseError):
                release._verify_snapshot_assets(expected)

        with release_manifest_fixture() as fixture:
            with ExitStack() as stack:
                stack.enter_context(mock.patch.object(release, 'ROOT_DIR', fixture['root']))
                stack.enter_context(
                    mock.patch.object(release, 'BUILD_TARGETS', fixture['targets'])
                )
                snapshot_dir, expectations = release._snapshot_assets(fixture['manifest'])
                try:
                    release._verify_snapshot_assets(expectations)
                finally:
                    release.shutil.rmtree(snapshot_dir, ignore_errors=True)

                with open(fixture['checksum'], 'w', encoding='ascii') as stream:
                    stream.write('{}  wrong.exe\n'.format(
                        fixture['manifest']['artifact']['sha256']
                    ))
                with self.assertRaises(release.ReleaseError):
                    release._snapshot_assets(fixture['manifest'])

                with open(fixture['checksum'], 'w', encoding='ascii', newline='\n') as stream:
                    stream.write('{}  SeavoExplorer.exe\n'.format(
                        fixture['manifest']['artifact']['sha256']
                    ))
                replaced_manifest = json.loads(json.dumps(fixture['manifest']))
                replaced_manifest['source']['commit'] = 'c' * 40
                with open(fixture['manifest_path'], 'w', encoding='utf-8') as stream:
                    json.dump(replaced_manifest, stream)
                with self.assertRaises(release.ReleaseError):
                    release._snapshot_assets(fixture['manifest'])

    def test_release_state_only_treats_explicit_not_found_as_absent(self):
        not_found = SimpleNamespace(
            returncode=1,
            stdout='',
            stderr='release not found',
        )
        auth_error = SimpleNamespace(
            returncode=1,
            stdout='',
            stderr='authentication failed',
        )
        with mock.patch.object(release, 'run_command', return_value=not_found):
            self.assertIsNone(release._release_state('v1.2.3'))
        with mock.patch.object(release, 'run_command', return_value=auth_error):
            with self.assertRaises(release.ReleaseError):
                release._release_state('v1.2.3')

    def test_draft_rejects_extra_assets_and_non_draft_state(self):
        manifest = {
            'source': {'commit': 'a' * 40},
            'artifact': {
                'name': 'SeavoExplorer.exe',
                'size': 3,
                'sha256': 'B' * 64,
            },
        }
        base = {
            'isDraft': True,
            'isImmutable': False,
            'isPrerelease': False,
            'tagName': 'v1.2.3',
            'targetCommitish': 'main',
            'name': 'SeavoExplorer v1.2.3',
            'body': release._notes_prefix(manifest),
            'assets': [],
        }
        release._validate_draft_state(base, 'v1.2.3', manifest, {'allowed.exe'})
        with self.assertRaises(release.ReleaseError):
            release._validate_draft_state(
                dict(base, body='{} {}'.format('a' * 40, 'B' * 64)),
                'v1.2.3',
                manifest,
                {'allowed.exe'},
            )
        with self.assertRaises(release.ReleaseError):
            release._validate_draft_state(
                dict(base, assets=[{'name': 'unexpected.bin'}]),
                'v1.2.3',
                manifest,
                {'allowed.exe'},
            )
        with self.assertRaises(release.ReleaseError):
            release._validate_draft_state(
                dict(base, isDraft=False),
                'v1.2.3',
                manifest,
                {'allowed.exe'},
            )

class CodeSigningTests(unittest.TestCase):
    def test_signing_config_defaults_to_none(self):
        with mock.patch.dict(os.environ, {'SEAVO_SIGN_MODE': 'none'}, clear=False):
            config = build_support.signing_config()
        self.assertEqual(config['mode'], 'none')
        self.assertFalse(config['signed'])

    def test_signing_config_rejects_unknown_mode(self):
        with mock.patch.dict(os.environ, {'SEAVO_SIGN_MODE': 'magic'}, clear=False):
            with self.assertRaises(build_support.BuildError):
                build_support.signing_config()

    def test_signing_config_requires_thumbprint_for_store(self):
        with mock.patch.dict(os.environ, {
            'SEAVO_SIGN_MODE': 'store',
            'SEAVO_SIGN_CERT_SHA1': '',
        }, clear=False):
            with mock.patch.object(build_support, '_find_signtool', return_value='signtool.exe'):
                with self.assertRaises(build_support.BuildError):
                    build_support.signing_config()

    def test_pfx_sign_command_redacts_password(self):
        with tempfile.TemporaryDirectory() as root:
            pfx = os.path.join(root, 'cert.pfx')
            with open(pfx, 'wb') as stream:
                stream.write(b'pfx')
            config = {
                'mode': 'pfx',
                'signtool': 'signtool.exe',
                'pfx': pfx,
                'pfx_password': 'super-secret',
                'timestamp_url': 'http://timestamp.example',
            }
            with mock.patch.object(build_support, 'run_command') as run:
                with mock.patch.object(build_support, 'signature_info', return_value={
                    'status': 'Valid',
                    'subject': 'CN=Test',
                    'thumbprint': 'ABC',
                    'self_signed': False,
                    'timestamp_subject': 'TSA',
                }):
                    result = build_support.sign_executable('app.exe', config)
            command = run.call_args.args[0]
            display = run.call_args.kwargs['display_command']
            self.assertIn('super-secret', command)
            self.assertNotIn('super-secret', display)
            self.assertIn('********', display)
            self.assertTrue(result['signed'])
            self.assertTrue(result['verified'])

    def test_non_signing_subprocess_environments_drop_signing_secrets(self):
        injected = {
            'SEAVO_SIGN_MODE': 'pfx',
            'SEAVO_SIGN_PFX': r'C:\secret\cert.pfx',
            'SEAVO_SIGN_PFX_PASSWORD': 'super-secret',
            'SEAVO_SIGN_CERT_SHA1': 'ABCDEF',
            'SEAVO_REQUIRE_SIGNING': '1',
        }
        with mock.patch.dict(os.environ, injected, clear=False):
            environment = build_support.build_subprocess_environment('onedir')
            runtime_environment = build_support.runtime_subprocess_environment()
            signing_environment = build_support.build_subprocess_environment(
                'onedir', preserve_signing=True
            )
        for candidate in (environment, runtime_environment):
            for name in injected:
                self.assertNotIn(name, candidate)
        self.assertEqual(signing_environment['SEAVO_SIGN_PFX_PASSWORD'], 'super-secret')
        self.assertEqual(signing_environment['SEAVO_SIGN_PFX'], r'C:\secret\cert.pfx')

    def test_run_command_default_environment_omits_signing_secrets(self):
        injected = {
            'SEAVO_SIGN_PFX_PASSWORD': 'super-secret',
            'SEAVO_SIGN_PFX': r'C:\secret\cert.pfx',
        }
        result = SimpleNamespace(returncode=0)
        with mock.patch.dict(os.environ, injected, clear=False):
            with mock.patch.object(build_support.subprocess, 'run', return_value=result) as run:
                build_support.run_command(['git', 'status'])
        passed = run.call_args.kwargs['env']
        self.assertNotIn('SEAVO_SIGN_PFX_PASSWORD', passed)
        self.assertNotIn('SEAVO_SIGN_PFX', passed)
        self.assertIn('PATH', passed)

    def test_release_build_subprocess_explicitly_preserves_signing_environment(self):
        with mock.patch.dict(
            os.environ,
            {
                'SEAVO_SIGN_PFX_PASSWORD': 'super-secret',
                'SEAVO_SIGN_PFX': r'C:\secret\cert.pfx',
            },
            clear=False,
        ):
            environment = release._build_child_environment()
        self.assertEqual(environment['SEAVO_SIGN_PFX_PASSWORD'], 'super-secret')
        self.assertEqual(environment['SEAVO_SIGN_PFX'], r'C:\secret\cert.pfx')

    def test_release_notes_reflect_actual_signing_state(self):
        cases = (
            ({'mode': 'none', 'signed': False}, '尚未进行', False),
            (
                {
                    'mode': 'pfx', 'signed': True, 'verified': False,
                    'trusted': False, 'self_signed': True,
                },
                '自签名证书',
                True,
            ),
            (
                {
                    'mode': 'pfx', 'signed': True, 'verified': False,
                    'trusted': False, 'self_signed': False,
                },
                '未能验证',
                True,
            ),
            (
                {
                    'mode': 'store', 'signed': True, 'verified': True,
                    'trusted': True, 'self_signed': False,
                },
                '受信任证书',
                True,
            ),
            (
                {
                    'mode': 'pfx', 'signed': True, 'verified': True,
                    'trusted': True, 'self_signed': True,
                },
                '自签名证书',
                True,
            ),
        )
        for signing, expected, signed in cases:
            with self.subTest(signing=signing):
                manifest = {
                    'source': {'commit': 'a' * 40},
                    'artifact': {
                        'name': 'SeavoExplorer.exe',
                        'size': 3,
                        'sha256': 'B' * 64,
                    },
                    'code_signing': signing,
                }
                notes = release._notes_prefix(manifest)
                self.assertIn(expected, notes)
                if signed:
                    self.assertNotIn('尚未进行 Authenticode 代码签名', notes)
                if signing.get('self_signed'):
                    self.assertNotIn('已使用受信任证书', notes)

    def test_public_signing_manifest_excludes_secrets(self):
        public = build_support.public_signing_manifest({
            'mode': 'pfx',
            'signed': True,
            'verified': False,
            'trusted': False,
            'self_signed': True,
            'subject': 'CN=Test',
            'thumbprint': 'ABC',
            'status': 'UnknownError',
            'timestamp_subject': '',
            'pfx': r'C:\\secrets\\cert.pfx',
            'pfx_password': 'super-secret',
        })
        self.assertNotIn('pfx', public)
        self.assertNotIn('pfx_password', public)
        self.assertNotIn('super-secret', repr(public))
        self.assertEqual(public['mode'], 'pfx')
        self.assertTrue(public['signed'])

    def test_validate_code_signing_policy(self):
        build_support.validate_code_signing(
            {'mode': 'none', 'signed': False}, require_signed=False, allow_untrusted=False)
        with self.assertRaises(build_support.BuildError):
            build_support.validate_code_signing(
                {'mode': 'none', 'signed': False}, require_signed=True, allow_untrusted=False)
        build_support.validate_code_signing(
            {'mode': 'store', 'signed': True, 'verified': False},
            require_signed=True,
            allow_untrusted=True,
        )
        with self.assertRaises(build_support.BuildError):
            build_support.validate_code_signing(
                {'mode': 'store', 'signed': True, 'verified': False},
                require_signed=True,
                allow_untrusted=False,
            )
        with self.assertRaises(build_support.BuildError) as ctx:
            build_support.validate_code_signing(
                {
                    'mode': 'none',
                    'signed': False,
                    'pfx_password': 'super-secret',
                },
                require_signed=False,
            )
        self.assertIn('pfx_password', str(ctx.exception))
        self.assertNotIn('super-secret', str(ctx.exception))

    def test_release_artifacts_reject_unknown_signing_keys(self):
        with release_manifest_fixture() as fixture:
            fixture['manifest']['code_signing'] = {
                'mode': 'none',
                'signed': False,
                'verified': False,
                'trusted': False,
                'self_signed': False,
                'subject': '',
                'thumbprint': '',
                'status': 'NotSigned',
                'timestamp_subject': '',
                'pfx': r'C:\secrets\cert.pfx',
            }
            with open(fixture['manifest_path'], 'w', encoding='utf-8') as stream:
                json.dump(fixture['manifest'], stream)
            with self.assertRaises(build_support.BuildError) as ctx:
                build_support.validate_release_artifacts('0.5.0', 'a' * 40)
            self.assertIn('未公开字段', str(ctx.exception))
            self.assertIn('pfx', str(ctx.exception))

    def test_release_artifacts_require_signing_fields_match_exe(self):
        with release_manifest_fixture() as fixture:
            fixture['manifest']['code_signing'] = {
                'mode': 'store',
                'signed': True,
                'verified': True,
                'trusted': True,
                'self_signed': True,
                'subject': 'CN=Fake',
                'thumbprint': 'ABC',
                'status': 'Valid',
                'timestamp_subject': '',
            }
            with open(fixture['manifest_path'], 'w', encoding='utf-8') as stream:
                json.dump(fixture['manifest'], stream)
            with mock.patch.dict(os.environ, {
                'SEAVO_REQUIRE_SIGNING': '0',
                'SEAVO_SIGN_ALLOW_UNTRUSTED': '1',
            }, clear=False):
                with self.assertRaises(build_support.BuildError) as ctx:
                    build_support.validate_release_artifacts('0.5.0', 'a' * 40)
            self.assertIn('实际签名不一致', str(ctx.exception))

    def test_self_signed_untrusted_matches_actual_status(self):
        actual = {
            'status': 'UnknownError',
            'subject': 'CN=SeavoExplorer Development',
            'thumbprint': 'aabbcc',
            'self_signed': True,
            'timestamp_subject': '',
        }
        with release_manifest_fixture() as fixture:
            fixture['manifest']['code_signing'] = {
                'mode': 'store',
                'signed': True,
                'verified': False,
                'trusted': False,
                'self_signed': True,
                'subject': 'CN=SeavoExplorer Development',
                'thumbprint': 'AABBCC',
                'status': 'UnknownError',
                'timestamp_subject': '',
            }
            with open(fixture['manifest_path'], 'w', encoding='utf-8') as stream:
                json.dump(fixture['manifest'], stream)
            with mock.patch.object(build_support, 'signature_info', return_value=actual):
                with mock.patch.dict(os.environ, {
                    'SEAVO_REQUIRE_SIGNING': '1',
                    'SEAVO_SIGN_ALLOW_UNTRUSTED': '1',
                }, clear=False):
                    manifest = build_support.validate_release_artifacts(
                        '0.5.0', 'a' * 40
                    )
            self.assertEqual(
                manifest['code_signing']['subject'],
                'CN=SeavoExplorer Development',
            )
            with mock.patch.dict(os.environ, {'SEAVO_SIGN_ALLOW_UNTRUSTED': '1'}):
                with mock.patch.object(build_support, 'signature_info', return_value=dict(actual, status='HashMismatch')):
                    with self.assertRaisesRegex(build_support.BuildError, '摘要与内容不匹配'):
                        build_support.validate_release_artifacts('0.5.0', 'a' * 40)

    def test_make_self_signed_cert_script_refuses_overwrite(self):
        script = os.path.join(build_support.ROOT_DIR, 'make_self_signed_cert.ps1')
        with open(script, encoding='utf-8') as stream:
            text = stream.read()
        self.assertIn('SeavoExplorer-dev.cer', text)
        self.assertIn('SeavoExplorer-dev.pfx', text)
        self.assertIn('已存在，拒绝覆盖', text)
        self.assertNotIn('Export-Certificate -Cert $cert -FilePath $cerPath -Force', text)

    def test_run_command_timeout_raises_build_error(self):
        expired = build_support.subprocess.TimeoutExpired(cmd=['hung'], timeout=1)
        with mock.patch.object(build_support.subprocess, 'run', side_effect=expired):
            with self.assertRaises(build_support.BuildError) as ctx:
                build_support.run_command(['hung'], timeout=1)
        self.assertIn('超时', str(ctx.exception))

    def test_find_signtool_prefers_explicit_env(self):
        with tempfile.TemporaryDirectory() as root:
            tool = os.path.join(root, 'signtool.exe')
            with open(tool, 'wb') as stream:
                stream.write(b'x')
            with mock.patch.dict(os.environ, {'SEAVO_SIGNTOOL': tool}, clear=False):
                self.assertEqual(build_support._find_signtool(), tool)


if __name__ == '__main__':
    unittest.main()
