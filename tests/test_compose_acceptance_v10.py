"""Behavioral orchestration controls using process doubles, never Docker proof.

Orchestration cases use a private committed fixture repository, an inert socket
node, and explicitly synthetic Docker/HTTP command doubles. Attachment cases
exercise the actual HTTP client through in-process ASGI and real SQLite/files.
No real daemon, image, container, TCP listener, or remote endpoint is contacted.
"""
import hashlib
import asyncio
from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

import httpx

from tests import test_integration as integration
from tests.ci_http_smoke import check_stack


ROOT = Path(__file__).resolve().parents[1]
DOCKER_DOUBLE = r'''#!/usr/bin/env python3
import hashlib, json, os, subprocess, sys
from pathlib import Path

args = sys.argv[1:]
state_path = Path(os.environ['COMPOSE_DOUBLE_STATE'])
trace = Path(os.environ['COMPOSE_DOUBLE_TRACE'])
with trace.open('a') as out:
    out.write(json.dumps(args) + '\n')
if len(args) < 3 or args[0] not in ('--host', '--context'):
    raise SystemExit('Explicit Docker endpoint required by double')
args = args[2:]
state = json.loads(state_path.read_text()) if state_path.exists() else {'active': False, 'volumes': False, 'cycle': 0}
fault = os.environ.get('COMPOSE_DOUBLE_FAULT', '')
services = ('access', 'livestock-core', 'supply-service', 'economics-service', 'tracking-service', 'web')
def save(): state_path.write_text(json.dumps(state))
def volume(service): return state['project'] + '_' + service + '_data'
if args[:2] == ['context', 'inspect']:
    print('tcp://foreign.invalid:2375' if fault == 'remote-default' else 'unix:///var/run/docker.sock')
elif args[0] == 'ps':
    if fault == 'collision': print('already-existing-container')
    elif state['active']: print('owned-container')
elif args[:2] == ['volume', 'ls']:
    if state['volumes']: print('owned-volume')
elif args[0] == 'version':
    print('SYNTHETIC Docker command double; no engine executed')
elif args[:2] == ['compose', 'version']:
    print('SYNTHETIC Compose command double')
elif args[0] == 'compose':
    project = args[args.index('--project-name') + 1]
    if 'project' in state and project != state['project']: raise SystemExit('Project changed')
    state['project'] = project
    operations = [x for x in ('config', 'build', 'run', 'up', 'down', 'ps') if x in args]
    if len(operations) != 1: raise SystemExit('Unknown synthetic Compose call')
    operation = operations[0]
    if operation == 'build' and fault == 'build': raise SystemExit(17)
    layers = [Path(args[index + 1]) for index, value in enumerate(args) if value == '-f']
    overrides = {}
    for path in layers:
        if path.suffix == '.json': overrides.update(json.loads(path.read_text())['services'])
    if operation == 'build':
        contexts = {entry['build']['context'] for entry in overrides.values()}
        if len(contexts) != 1: raise SystemExit('Build contexts differ')
        source = Path(contexts.pop())
        if source != layers[0].parent.parent or not source.is_dir():
            raise SystemExit('Compose inputs do not share the committed snapshot')
        state['built_source_hashes'] = {path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                                        for path in sorted(source.rglob('*')) if path.is_file()}
        state['images'] = {name: overrides[name]['image'] for name in services}
    if operation == 'run':
        state['bootstrap_image'] = overrides['bootstrap']['image']
        if state['bootstrap_image'] != state['images']['access']:
            raise SystemExit('Bootstrap did not select this attempt access image')
    if operation == 'up': state.update(active=True, volumes=True, cycle=state['cycle'] + 1)
    if operation == 'down':
        if '--volumes' in args and fault == 'cleanup': raise SystemExit(19)
        state['active'] = False
        if '--volumes' in args: state['volumes'] = False
    if operation == 'ps':
        for service in services: print('synthetic-' + str(state['cycle']) + '-' + service)
    save()
elif args[:2] == ['container', 'inspect']:
    records = []
    for service in services:
        records.append({'Id': 'synthetic-' + str(state['cycle']) + '-' + service,
          'Image': 'synthetic-image-' + service, 'Config': {'Image': state['images'][service],
          'Labels': {'com.docker.compose.service': service, 'com.docker.compose.project': state['project']}},
          'State': {'Status': 'running', 'Health': {'Status': 'healthy'}},
          'Mounts': [] if service == 'web' else [{'Type': 'volume', 'Name': volume(service), 'Destination': '/data', 'RW': True}]})
    print(json.dumps(records))
elif args[:2] == ['image', 'inspect']:
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    print(json.dumps([{'Id': image, 'Config': {'Labels': {'org.opencontainers.image.revision': commit}},
                      'RepoDigests': [], 'Os': 'linux', 'Architecture': 'synthetic'} for image in args[2:]]))
elif args[:2] == ['volume', 'inspect']:
    print(json.dumps([{'Name': name, 'Labels': {'com.docker.compose.project': state['project']},
                      'Driver': 'synthetic', 'CreatedAt': 'synthetic-fixed-identity'} for name in args[2:]]))
else:
    raise SystemExit('Unsupported Docker double call: ' + repr(args))
'''
HTTP_DOUBLE = r'''import argparse, json, os
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('origin');p.add_argument('username');p.add_argument('password_file');p.add_argument('--phase');p.add_argument('--witness',type=Path);a=p.parse_args()
if a.phase == 'verify' and os.environ.get('COMPOSE_DOUBLE_FAULT') == 'verify':
    raise SystemExit('Synthetic lost persistence: no reseeding allowed')
identity={'animal_id':'synthetic-animal','farm_id':'synthetic-farm','operation_id':'synthetic-operation',
          'attachment_id':'synthetic-attachment','attachment_sha256':'synthetic-content-hash',
          'attachment_size_bytes':42,'attachment_operation_id':'synthetic-attachment-operation'}
if a.phase == 'create':
    with a.witness.open('x') as out: json.dump(identity,out)
elif json.loads(a.witness.read_text()) != identity: raise SystemExit('Synthetic witness changed')
print(json.dumps({**identity,'phase':a.phase,'synthetic_orchestration_double':True}))
'''


class ComposeAcceptanceV10Tests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='livestock-compose-orchestration-v10-')
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.repo = self.work / 'fixture-repo'
        (self.repo / 'tools').mkdir(parents=True)
        (self.repo / 'tests').mkdir()
        shutil.copyfile(ROOT / 'tools/run_compose_acceptance.sh', self.repo / 'tools/run_compose_acceptance.sh')
        shutil.copyfile(ROOT / 'tests/ci_compose_smoke.sh', self.repo / 'tests/ci_compose_smoke.sh')
        (self.repo / 'tests/ci_http_smoke.py').write_text(HTTP_DOUBLE)
        (self.repo / '.gitignore').write_text('node_modules/\n')
        (self.repo / '.dockerignore').write_text('**\n!deployment/**\n!services/**\n')
        (self.repo / 'deployment').mkdir()
        (self.repo / 'deployment/compose.yaml').write_text('# Synthetic Compose fixture, parsed only by the double.\n')
        (self.repo / 'deployment/compose.bootstrap.yaml').write_text('# Synthetic bootstrap fixture.\n')
        (self.repo / 'services').mkdir()
        (self.repo / 'services/tracked-input.txt').write_text('Committed build input\n')
        self.bin = self.work / 'bin'; self.bin.mkdir()
        docker = self.bin / 'docker'; docker.write_text(DOCKER_DOUBLE); docker.chmod(0o700)
        self.trace = self.work / 'docker-commands.jsonl'
        self.endpoint = self.work / 'synthetic-docker.sock'
        # A filesystem-only fixture satisfies the endpoint type check without
        # opening a network/Unix socket. The Docker double never connects to it.
        os.mknod(self.endpoint, stat.S_IFSOCK | 0o600)
        self.env = {'PATH': str(self.bin) + os.pathsep + os.defpath,
                    'PYTHONDONTWRITEBYTECODE': '1', 'COMPOSE_DOUBLE_STATE': str(self.work / 'double-state.json'),
                    'COMPOSE_DOUBLE_TRACE': str(self.trace)}
        for command in (['git', 'init', '-q'], ['git', 'add', '.'],
                        ['git', '-c', 'user.name=Local test fixture', '-c', 'user.email=fixture@example.invalid',
                         'commit', '-qm', 'Synthetic orchestration fixture']):
            subprocess.run(command, cwd=self.repo, env=self.env, check=True, capture_output=True, timeout=5)
        self.evidence = self.work / 'evidence'

    def invoke(self, *, extra_env=None, arguments=None, hosted=False):
        env = {**self.env, **(extra_env or {})}
        command = ['bash', 'tests/ci_compose_smoke.sh'] if hosted else [
            'bash', 'tools/run_compose_acceptance.sh', '--mode', 'local',
            '--socket', str(self.endpoint), '--evidence-dir', str(self.evidence)]
        command += arguments or []
        return subprocess.run(command, cwd=self.repo, env=env, capture_output=True, text=True, timeout=25)

    def calls(self):
        return [json.loads(row) for row in self.trace.read_text().splitlines()] if self.trace.exists() else []

    def test_local_rejects_inherited_contexts_before_any_docker_command(self):
        for name in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH',
                     'BUILDX_BUILDER', 'BUILDKIT_HOST', 'COMPOSE_FILE', 'COMPOSE_PROFILES'):
            with self.subTest(selector=name):
                result = self.invoke(extra_env={name: 'foreign-selection'})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse(self.evidence.exists())

    def test_local_identity_and_absent_socket_are_refused_without_engine_claim(self):
        for extra_env, arguments in [({'GITHUB_ACTIONS': 'true'}, []),
                                     ({}, ['--socket', str(self.work / 'missing.sock')])]:
            with self.subTest(environment=extra_env, arguments=arguments):
                result = self.invoke(extra_env=extra_env, arguments=arguments)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls(), [])
                self.assertFalse(self.evidence.exists())

    def test_dirty_source_is_rejected_before_engine_contact(self):
        (self.repo / 'uncommitted-change.txt').write_text('Synthetic dirty source')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('clean committed source', result.stderr)
        self.assertEqual(self.calls(), [])

    def test_evidence_inside_source_or_existing_attempt_is_never_overwritten(self):
        result = self.invoke(arguments=['--evidence-dir', str(self.repo / 'evidence')])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [])
        self.evidence.mkdir(); marker = self.evidence / 'original'; marker.write_text('keep')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(marker.read_text(), 'keep')
        self.assertEqual(self.calls(), [])

    def test_preexisting_project_is_refused_without_cleanup(self):
        result = self.invoke(extra_env={'COMPOSE_DOUBLE_FAULT': 'collision'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('no cleanup was attempted', result.stderr)
        self.assertFalse(any('down' in call for call in self.calls()))
        self.assertFalse(self.evidence.exists())

    def test_local_orchestration_keeps_context_image_and_volume_identity_without_github_flags(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        context = json.loads((self.evidence / 'execution-context.json').read_text())
        terminal = json.loads((self.evidence / 'result.json').read_text())
        comparison = json.loads((self.evidence / 'comparison.json').read_text())
        self.assertEqual(context['execution_context'], 'local_docker')
        self.assertFalse(context['github_identity_synthesized'])
        self.assertFalse(terminal['hosted_ci_accepted'])
        self.assertEqual(terminal['status'], 'PASSED')
        self.assertEqual((comparison['recreated_containers'], comparison['preserved_named_volumes']), (6, 5))
        self.assertTrue(all(call[:2] == ['--host', 'unix://' + str(self.endpoint)] for call in self.calls()))
        mutations = [call for call in self.calls() if 'compose' in call and any(word in call for word in ('build', 'run', 'up', 'down'))]
        self.assertTrue(all(call[call.index('--project-name') + 1] == context['project'] for call in mutations))
        self.assertEqual(sum('up' in call for call in mutations), 2)
        self.assertEqual(sum('build' in call and call[-2:] == ['--builder', 'default'] for call in mutations), 1)
        self.assertEqual(list(self.work.glob('livestock-compose.*')), [])
        self.assertFalse(any('prune' in call for call in self.calls()))
        sums = (self.evidence / 'SHA256SUMS').read_text().splitlines()
        names = set()
        for line in sums:
            digest, name = line.split('  ', 1)
            self.assertEqual(hashlib.sha256((self.evidence / name).read_bytes()).hexdigest(), digest)
            names.add(name)
        self.assertIn('result.json', names)
        self.assertIn('cleanup.json', names)
        self.assertIn('execution-context.json', names)

    def test_build_uses_only_committed_bytes_and_project_owned_image_names(self):
        ignored = self.repo / 'services/web/static/node_modules/probe.js'
        ignored.parent.mkdir(parents=True)
        ignored.write_text('Ignored content must never enter the accepted image\n')
        self.assertEqual(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'],
                                                cwd=self.repo, text=True), '')
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads((self.work / 'double-state.json').read_text())
        tracked = subprocess.check_output(['git', 'ls-files', '-z'], cwd=self.repo).decode().split('\0')
        expected = {name: hashlib.sha256((self.repo / name).read_bytes()).hexdigest() for name in tracked if name}
        self.assertEqual(state['built_source_hashes'], expected)
        self.assertNotIn(ignored.relative_to(self.repo).as_posix(), state['built_source_hashes'])
        self.assertTrue(ignored.is_file(), 'Excluding ignored inputs must not remove user worktree files')
        context = json.loads((self.evidence / 'execution-context.json').read_text())
        source = json.loads((self.evidence / 'build-source.json').read_text())
        self.assertEqual(source['source_commit'], context['source_commit'])
        self.assertEqual(source['source_tree'], context['source_tree'])
        self.assertEqual(source['tracked_files'], len(expected))
        self.assertEqual(source['source_manifest_sha256'],
                         hashlib.sha256((self.evidence / 'source-files.sha256').read_bytes()).hexdigest())
        self.assertEqual(state['images'], source['owned_image_tags'])
        self.assertEqual(state['bootstrap_image'], source['owned_image_tags']['access'])
        self.assertTrue(all(tag == context['project'] + '-' + name + ':acceptance'
                            for name, tag in state['images'].items()))

    def test_build_failure_is_preserved_and_only_owned_project_is_cleaned(self):
        sentinel = self.work / 'unrelated'; sentinel.mkdir(); (sentinel / 'keep').write_text('untouched')
        result = self.invoke(extra_env={'COMPOSE_DOUBLE_FAULT': 'build'})
        self.assertEqual(result.returncode, 17, result.stdout + result.stderr)
        terminal = json.loads((self.evidence / 'result.json').read_text())
        self.assertEqual(terminal['status'], 'FAILED')
        self.assertFalse(terminal['docker_accepted'])
        self.assertTrue(terminal['fixture_and_project_cleanup_succeeded'])
        self.assertFalse(any('up' in call for call in self.calls()))
        self.assertEqual(sum('down' in call for call in self.calls()), 1)
        self.assertEqual((sentinel / 'keep').read_text(), 'untouched')

    def test_failed_persistence_verification_cannot_become_success(self):
        result = self.invoke(extra_env={'COMPOSE_DOUBLE_FAULT': 'verify'})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads((self.evidence / 'http-witness.json').read_text())['animal_id'], 'synthetic-animal')
        terminal = json.loads((self.evidence / 'result.json').read_text())
        self.assertEqual(terminal['status'], 'FAILED')
        self.assertFalse(terminal['docker_accepted'])
        self.assertTrue(terminal['fixture_and_project_cleanup_succeeded'])
        self.assertFalse((self.evidence / 'comparison.json').exists())

    def test_cleanup_failure_blocks_acceptance_even_after_persistence_passes(self):
        result = self.invoke(extra_env={'COMPOSE_DOUBLE_FAULT': 'cleanup'})
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.evidence / 'comparison.json').is_file())
        terminal = json.loads((self.evidence / 'result.json').read_text())
        self.assertEqual(terminal['status'], 'FAILED')
        self.assertFalse(terminal['fixture_and_project_cleanup_succeeded'])
        self.assertFalse(terminal['docker_accepted'])

    def test_hosted_wrapper_preserves_default_guard_and_uses_same_owned_orchestration(self):
        result = self.invoke(hosted=True, extra_env={'RUNNER_TEMP': str(self.work), 'GITHUB_ACTIONS': 'false'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('disposable GitHub runner', result.stderr)
        self.assertEqual(self.calls(), [])
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.repo, text=True).strip()
        hosted = {'RUNNER_TEMP': str(self.work), 'GITHUB_ACTIONS': 'true', 'GITHUB_SHA': commit,
                  'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1'}
        result = self.invoke(hosted=True, extra_env=hosted)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        terminal = json.loads((self.work / 'compose-evidence/result.json').read_text())
        self.assertEqual(terminal['execution_context'], 'github_actions')
        self.assertEqual(terminal['project'], 'livestock-ci-123-1')
        self.assertTrue(all(call[:2] == ['--context', 'default'] for call in self.calls()))
        self.assertFalse(terminal['hosted_ci_accepted'], 'A script receipt cannot claim the hosted job itself passed')

    def test_hosted_remote_default_context_is_refused_before_any_mutation(self):
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.repo, text=True).strip()
        result = self.invoke(hosted=True, extra_env={
            'RUNNER_TEMP': str(self.work), 'GITHUB_ACTIONS': 'true', 'GITHUB_SHA': commit,
            'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1', 'COMPOSE_DOUBLE_FAULT': 'remote-default'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('default local Unix socket', result.stderr)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.calls()[0][:4], ['--context', 'default', 'context', 'inspect'])
        self.assertFalse((self.work / 'compose-evidence').exists())


class AttachmentWitnessV10Tests(unittest.IsolatedAsyncioTestCase):
    """Real BFF/Core persistence behind an in-process urllib transport adapter."""

    asyncSetUp = integration.ServiceIntegrationTests.asyncSetUp
    asyncTearDown = integration.ServiceIntegrationTests.asyncTearDown
    build_apps = integration.ServiceIntegrationTests.build_apps
    login = integration.ServiceIntegrationTests.login

    async def witness_request(self, phase):
        loop = asyncio.get_running_loop()
        case = self

        class ASGIOpener:
            def open(self, request, timeout):
                path = urlsplit(request.full_url).path
                case.http_calls.append((request.get_method(), path))
                pending = asyncio.run_coroutine_threadsafe(case.client.request(
                    request.get_method(), request.full_url, content=request.data,
                    headers=dict(request.header_items())), loop)
                response = pending.result(timeout)
                body = io.BytesIO(response.content)
                if response.status_code >= 400:
                    raise HTTPError(request.full_url, response.status_code, response.reason_phrase,
                                    response.headers, body)
                body.status, body.headers = response.status_code, response.headers
                return body

        password = self.root / 'acceptance-password'
        password.write_text('synthetic-only-password')
        password.chmod(0o600)
        with patch('tests.ci_http_smoke.build_opener', return_value=ASGIOpener()), redirect_stdout(io.StringIO()):
            return await asyncio.to_thread(check_stack, integration.ORIGIN, 'owner', password,
                                           witness_file=self.root / 'http-witness.json', phase=phase)

    async def recreate_apps(self):
        await self.client.aclose()
        self.build_apps()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.web, raise_app_exceptions=False),
                                       base_url=integration.ORIGIN)

    async def test_saved_attachment_metadata_and_bytes_are_read_before_any_business_replay(self):
        self.http_calls = []
        first = await self.witness_request('create')
        witness = self.root / 'http-witness.json'
        original = witness.read_bytes()
        saved = json.loads(original)
        content = (self.herd.state.attachment_dir / saved['attachment']['receipt']['id']).read_bytes()
        self.assertEqual(hashlib.sha256(content).hexdigest(), first['attachment_sha256'])
        self.assertEqual(len(content), first['attachment_size_bytes'])
        await self.recreate_apps()
        self.http_calls.clear()
        second = await self.witness_request('verify')
        self.assertEqual(witness.read_bytes(), original)
        for field in ('animal_id', 'farm_id', 'operation_id', 'attachment_id', 'attachment_operation_id',
                      'attachment_sha256', 'attachment_size_bytes'):
            self.assertEqual(first[field], second[field])
        endpoint = '/api/farms/' + self.farm + '/attachments'
        metadata_read = self.http_calls.index(('GET', endpoint))
        content_read = self.http_calls.index(('GET', endpoint + '/' + second['attachment_id']))
        first_replay = next(index for index, (method, path) in enumerate(self.http_calls)
                            if method == 'POST' and path.startswith('/api/farms/'))
        self.assertLess(metadata_read, content_read)
        self.assertLess(content_read, first_replay)
        self.assertTrue(second['attachment_metadata_verified'])
        self.assertTrue(second['attachment_content_verified'])
        with closing(sqlite3.connect(self.herd_db)) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM animals').fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM core_facts WHERE kind='attachments'").fetchone()[0], 1)

    async def test_missing_or_changed_attachment_fails_before_any_business_post(self):
        self.http_calls = []
        await self.witness_request('create')
        witness = self.root / 'http-witness.json'
        original_witness = witness.read_bytes()
        saved = json.loads(original_witness)
        media = self.herd.state.attachment_dir / saved['attachment']['receipt']['id']
        original_content = media.read_bytes()
        for damage in ('missing', 'same-size-content-change'):
            with self.subTest(damage=damage):
                if damage == 'missing':
                    media.unlink()
                else:
                    media.write_bytes(b'x' * len(original_content))
                await self.recreate_apps()
                self.http_calls.clear()
                with self.assertRaises(HTTPError) as error:
                    await self.witness_request('verify')
                self.assertEqual(error.exception.code, 503)
                self.assertFalse(any(method == 'POST' and path.startswith('/api/farms/')
                                     for method, path in self.http_calls))
                self.assertEqual(witness.read_bytes(), original_witness)
                with closing(sqlite3.connect(self.herd_db)) as connection:
                    self.assertEqual(connection.execute('SELECT count(*) FROM animals').fetchone()[0], 1)
                    self.assertEqual(connection.execute("SELECT count(*) FROM core_facts WHERE kind='attachments'").fetchone()[0], 1)
                media.write_bytes(original_content)
                media.chmod(0o600)


if __name__ == '__main__':
    unittest.main()
