"""Real MCP transport contracts against a deterministic local HTTP backend."""
import asyncio
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path

import httpx
from dethrottled_version import __version__
from dethrottled_workflow import INSTRUCTIONS
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

IDENTITY = {'version': 'older-backend-fixture'}
# The 1.12 tool surface per MCP_TOOL_PROFILE (tests/test_mcp_stdio.py holds the same).
PROFILES = {
    'full': {'search', 'fetch', 'research', 'search_and_fetch', 'crawl_site', 'corpus_search',
             'drive', 'document', 'fetch_job', 'server_info'},
    'core': {'search', 'fetch', 'research', 'document', 'drive', 'server_info'},
}
# A follow-up as the API emits it: arguments stay a valid REST body for endpoint.
FOLLOW_UP = {'tool': 'document', 'action': {'action': 'read'}, 'endpoint': '/documents/read',
             'arguments': {'document_id': 'doc_fixture', 'offset': 12000},
             'reason': 'fixture', 'automatic': False}
SKILL_FIXTURE = '# Skill fixture\n\nUse dethrottled for the web.\n'


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def answer(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Dethrottled-Version', 'fixture-version')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith('/v2/changelog'):
            self.answer({'version': 'fixture-version', 'path': self.path,
                         'releases': [], 'breaking': []})
            return
        if self.path == '/skill':
            data = SKILL_FIXTURE.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/markdown; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('X-Dethrottled-Version', 'fixture-version')
            self.send_header('X-Dethrottled-Skill-Sha256', 'fixture-skill-sha')
            self.end_headers()
            self.wfile.write(data)
            return
        self.answer(dict(IDENTITY))

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path == '/search':
            self.answer([{'url': f'https://example.org/{i}', 'title': f'Source {i}',
                          'echo_domains': payload.get('domains', []),
                          'echo_excluded': payload.get('exclude_domains', []),
                          'echo_namespace': payload.get('evidence_namespace'),
                          'score': None, 'search_attempts': [{'engine': 'web', 'count': 1}],
                          'date_engines': {'yahoo': {'status': 'resting', 'count': 0}},
                          'snippet': 'Known fact: 7341 tonnes.\nQuoted "evidence" — café.'}
                         for i in range(payload['limit'])])
        elif self.path == '/v2/search':
            outcome, degraded = {
                'partial': ('partial_results', True), 'empty': ('no_results', False),
                'down': ('unavailable', True), 'unknown': ('indeterminate', True),
            }[payload['query']]
            rows = ([{'url': 'https://example.org/first'},
                     {'url': 'https://example.org/second'}] if outcome == 'partial_results' else [])
            self.answer({'results': rows, 'status': 'ok' if rows else 'no_results_or_degraded',
                         'outcome': outcome, 'degraded': degraded,
                         'attempts': [{'provider': 'web', 'status': 'http_429' if degraded
                                      else 'no_results', 'retry_after_seconds': 30}]})
        elif self.path == '/research':
            self.answer({'echo_domains': payload.get('domains', []),
                         'echo_max_ms': payload.get('max_ms', 'unset'),
                         'sources': [{'id': f'S{i}', 'content': '7341 tonnes'}
                                     for i in range(payload['max_sources'])]})
        elif self.path == '/search-and-fetch':
            self.answer({'echo_domains': payload.get('domains', [])})
        elif self.path == '/drive':
            self.answer({'ok': True, 'steps': [], 'access': {'status': 'challenge'},
                         'events': {'network_policy_blocks': [
                             {'domain': 'frame.example', 'reason': 'network_policy:document_host'},
                         ]}, 'screenshot_b64':
                         'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jHHsAAAAASUVORK5CYII='})
        elif self.path == '/fetch':
            self.answer([{'content': 'X' * (payload['max_chars'] - 13) + '7341 tonnes!!',
                          'echo_selectors': payload.get('selectors', {}),
                          'echo_urls': payload.get('urls'),
                          'workflow': {'next_actions': [dict(FOLLOW_UP)]}}])
        elif self.path == '/documents/read':
            self.answer({'echo': payload})
        elif self.path == '/documents/status':
            self.answer({'document': {'document_id': 'doc_by_url'}}
                        if payload.get('url') == 'https://93.184.216.34/kept' else {})
        elif self.path == '/jobs/read':
            self.answer({'echo': payload})
        elif self.path == '/site/crawl':
            self.answer({'mode': payload.get('mode'), 'echo_urls': payload.get('urls'),
                         'max_discovery_requests': payload.get('max_discovery_requests')})
        elif self.path == '/jobs/fetch':
            self.answer({'selectors': payload.get('selectors'),
                         'response_format': payload.get('response_format')})
        else:
            self.answer({'ok': True})


async def verify(url, rest_url, token, registry):
    headers = {'Authorization': 'Bearer ' + token}
    async with httpx.AsyncClient(base_url=url) as http:
        reply = await http.get('/health')
        health = reply.json()
        assert health['version'] == __version__
        # MCP responses name the API build too (missing on MCP until 1.9.9).
        assert reply.headers.get('X-Dethrottled-Version') == 'older-backend-fixture'
        assert reply.headers.get('X-Dethrottled-Adapter-Version') == __version__
        refused = await http.post('/mcp', json={})
        assert refused.headers.get('X-Dethrottled-Version') == 'older-backend-fixture'
        assert health['sdk_version'] == '1.30.0'
        assert health['backend']['status'] == 'mismatch'
        assert (await http.post('/mcp', json={})).status_code == 401
        async with streamablehttp_client(url + '/mcp', headers=headers) as (read, write, _):
            async with ClientSession(read, write) as client:
                init = await client.initialize()
                assert init.serverInfo.version == __version__, init.serverInfo
                assert init.instructions and 'document action=read' in init.instructions
                assert init.instructions == INSTRUCTIONS
                resource = await client.read_resource('dethrottled://skill')
                assert resource.contents[0].text == SKILL_FIXTURE
                # What changed, from the running build (1.11).
                changes = await client.read_resource('dethrottled://changelog')
                assert json.loads(changes.contents[0].text)['path'] == '/v2/changelog'
                listing = await client.list_tools()
                assert {t.name for t in listing.tools} == PROFILES['full']
                # Clients that defer tool definitions load these three at once (1.14).
                always = {t.name for t in listing.tools
                          if (t.meta or {}).get('anthropic/alwaysLoad') is True}
                assert always == {'search', 'fetch', 'document'}, always
                for name in ('fetch', 'research'):
                    tool = next(t for t in listing.tools if t.name == name)
                    assert tool.inputSchema['properties']['response_format']['default'] == 'concise'
                drive = next(t for t in listing.tools if t.name == 'drive')
                assert all(s in json.dumps(drive.inputSchema) for s in
                           ['scroll', 'read_state', 'expand_details'])
                extra = await client.call_tool('server_info', {'unexpected': True})
                assert extra.isError and 'extra' in str(extra.content).lower()
                private = await client.call_tool('fetch', {'urls': ['http://127.0.0.1/']})
                assert private.isError
                assert 'public HTTP(S) URLs are required' in str(private.content)
                dead = await client.call_tool('fetch', {'urls': ['https://zz-dead.invalid/']})
                assert dead.isError and 'host does not resolve' in str(dead.content)
                rows = await client.call_tool('search', {'query': 'fixture', 'limit': 15})
                assert not rows.isError and len(rows.content) == 15
                # MCP rows drop empty fields and the attempt log, keep date_engines (1.14).
                row = json.loads(rows.content[0].text)
                assert 'search_attempts' not in row and 'score' not in row
                assert row['date_engines']['yahoo']['status'] == 'resting'
                assert rows.structuredContent is None  # Preserve the legacy list contract.
                for query, expected, degraded in [
                        ('partial', 'partial_results', True), ('empty', 'no_results', False),
                        ('down', 'unavailable', True), ('unknown', 'indeterminate', True)]:
                    diagnosed = await client.call_tool('search', {
                        'query': query, 'diagnostics': True})
                    assert not diagnosed.isError
                    # search returns Any: the SDK preserves its JSON-text envelope.
                    envelope = (diagnosed.structuredContent or
                                json.loads(diagnosed.content[0].text))
                    assert envelope['outcome'] == expected and envelope['degraded'] == degraded
                    assert envelope['status'] == ('ok' if query == 'partial'
                                                   else 'no_results_or_degraded')
                    assert envelope['attempts'][0]['retry_after_seconds'] == 30
                    assert [r['url'] for r in envelope['results']] == (
                        ['https://example.org/first', 'https://example.org/second']
                        if query == 'partial' else [])
                values = [json.loads(block.text) for block in rows.content]
                assert values[-1]['url'] == 'https://example.org/14'
                assert all('7341 tonnes' in v['snippet'] and '\n' in v['snippet'] for v in values)
                assert all(block.text == json.dumps(value, ensure_ascii=False,
                           separators=(',', ':')) for block, value in zip(rows.content, values))
                compact_bytes = sum(len(b.text.encode()) for b in rows.content[:8])
                pretty_bytes = sum(len(json.dumps(v, ensure_ascii=False, indent=2).encode())
                                   for v in values[:8])
                assert compact_bytes < pretty_bytes
                filtered = await client.call_tool('search', {
                    'query': 'fixture', 'domains': ['example.org'],
                    'exclude_domains': ['ads.example.org'], 'limit': 1})
                assert not filtered.isError
                forwarded = json.loads(filtered.content[0].text)
                assert forwarded['echo_domains'] == ['example.org']
                assert forwarded['echo_excluded'] == ['ads.example.org']
                selected_search = await client.call_tool('search_and_fetch', {
                    'query': 'fixture', 'domains': ['example.org']})
                assert not selected_search.isError
                assert json.loads(selected_search.content[0].text)['echo_domains'] == [
                    'example.org']
                structured = await client.call_tool('server_info', {})
                assert structured.structuredContent['version'] == 'older-backend-fixture'
                assert json.loads(structured.content[0].text) == structured.structuredContent
                large = await client.call_tool('fetch', {'urls': ['https://93.184.216.34/'],
                                                       'max_chars': 200000})
                assert not large.isError
                assert '7341 tonnes' in json.loads(large.content[0].text)['content']
                selected = await client.call_tool('fetch', {
                    'urls': ['https://93.184.216.34/'],
                    'selectors': {'title': {'selector': 'h1'}}})
                assert not selected.isError
                assert json.loads(selected.content[0].text)['echo_selectors'] == {
                    'title': {'selector': 'h1'}}
                mapped = await client.call_tool('crawl_site', {
                    'urls': ['https://93.184.216.34/'], 'mode': 'map',
                    'max_discovery_requests': 2})
                assert not mapped.isError and mapped.structuredContent == {
                    'mode': 'map', 'max_discovery_requests': 2,
                    'echo_urls': ['https://93.184.216.34/']}
                single_map = await client.call_tool('crawl_site', {
                    'url': 'https://93.184.216.34/', 'mode': 'map'})
                assert not single_map.isError, single_map
                assert single_map.structuredContent[
                    'echo_urls'] == ['https://93.184.216.34/']
                single_read = await client.call_tool('fetch', {'url': 'https://93.184.216.34/'})
                assert not single_read.isError, single_read
                # next_actions come back as calls this profile can make (1.12).
                follow = json.loads(single_read.content[0].text)['workflow']['next_actions'][0]
                assert follow['tool'] == 'document' and 'action' not in follow
                assert follow['endpoint'] == '/documents/read'
                assert follow['arguments'] == {'action': 'read', 'document_id': 'doc_fixture',
                                               'offset': 12000}
                again = await client.call_tool(follow['tool'], follow['arguments'])
                assert not again.isError, again
                assert again.structuredContent['echo'] == {
                    'document_id': 'doc_fixture', 'offset': 12000, 'max_chars': 12000,
                    'response_format': 'concise', 'public_only': True,
                    'evidence_namespace': again.structuredContent['echo']['evidence_namespace']}
                wrong = await client.call_tool('document', {
                    'action': 'structure', 'document_id': 'doc_fixture', 'page_start': 2})
                assert wrong.isError  # an argument for another action is refused, not dropped
                # A retained document is found by its URL too (1.13.1).
                by_url = await client.call_tool('document', {
                    'action': 'read', 'url': 'https://93.184.216.34/kept'})
                assert not by_url.isError, by_url
                assert by_url.structuredContent['echo']['document_id'] == 'doc_by_url'
                unknown = await client.call_tool('document', {
                    'action': 'read', 'url': 'https://93.184.216.34/never'})
                assert unknown.isError and 'fetch it first' in unknown.content[0].text
                # Job reads page three sources at a time; read options are refused
                # with the reason (1.13.1).
                paged = await client.call_tool('fetch_job', {'action': 'read',
                                                             'job_id': 'job_fixture'})
                assert not paged.isError, paged
                echo = paged.structuredContent['echo']
                assert echo == {'job_id': 'job_fixture', 'cursor': 0, 'limit': 3,
                                'evidence_namespace': echo['evidence_namespace']}
                misplaced = await client.call_tool('fetch_job', {
                    'action': 'read', 'job_id': 'job_fixture', 'max_chars': 500})
                assert misplaced.isError and 'action=start' in misplaced.content[0].text
                # Every numeric bound the API enforces is in the schema (1.13.1).
                stale = await client.call_tool('fetch', {'url': 'https://93.184.216.34/',
                                                         'max_age': 99999999})
                assert stale.isError
                sized = await client.call_tool('research', {'question': 'fixture evidence'})
                assert not sized.isError and len(sized.structuredContent['sources']) == 8
                queued = await client.call_tool('fetch_job', {
                    'action': 'start', 'urls': ['https://93.184.216.34/'],
                    'selectors': {'title': {'selector': 'h1'}}, 'response_format': 'concise'})
                assert not queued.isError and queued.structuredContent == {
                    'selectors': {'title': {'selector': 'h1'}}, 'response_format': 'concise'}
                research = await client.call_tool('research', {
                    'question': 'fixture evidence', 'max_sources': 20, 'max_chars': 120000,
                    'queries': [f'facet {i}' for i in range(10)], 'domains': ['example.org']})
                assert not research.isError and len(research.structuredContent['sources']) == 20
                assert research.structuredContent['echo_domains'] == ['example.org']
                # Unset keeps the server's default budget; 0 asks for none (1.11).
                assert research.structuredContent['echo_max_ms'] == 'unset'
                unlimited = await client.call_tool('research', {
                    'question': 'fixture evidence', 'max_ms': 0})
                assert not unlimited.isError and unlimited.structuredContent['echo_max_ms'] == 0
                short = await client.call_tool('research', {
                    'question': 'fixture evidence', 'max_ms': 500})
                assert short.isError
                pixels = await client.call_tool('drive', {
                    'session': 'fixture-pixels', 'allowed_hosts': ['93.184.216.34'],
                    'steps': [], 'screenshot': 'failure'})
                assert not pixels.isError
                assert any(b.type == 'image' for b in pixels.content)
                assert 'screenshot_b64' not in pixels.structuredContent
                assert pixels.structuredContent['access']['status'] == 'challenge'
                assert pixels.structuredContent['events']['network_policy_blocks'] == [
                    {'domain': 'frame.example', 'reason': 'network_policy:document_host'},
                ]
                excessive = await client.call_tool('search', {'query': 'fixture', 'limit': 16})
                assert excessive.isError
        async with httpx.AsyncClient(base_url=rest_url, headers=headers) as rest:
            search = await rest.post('/search', json={'query': 'fixture', 'limit': 15})
            assert search.status_code == 200 and len(search.json()) == 15
            assert 'search_attempts' in search.json()[0]  # REST is unchanged.
            # Searches carry the caller's namespace, so the caller's own
            # retained pages can date its results (1.10).
            namespace = search.json()[0]['echo_namespace']
            assert namespace and namespace != 'local'
            research = await rest.post('/research', json={
                'question': 'fixture evidence', 'max_sources': 20, 'max_chars': 120000,
                'queries': [f'facet {i}' for i in range(10)]})
            assert research.status_code == 200 and len(research.json()['sources']) == 20
            unlimited = await rest.post('/research', json={'question': 'fixture evidence',
                                                           'max_sources': 1, 'max_ms': 0})
            assert unlimited.status_code == 200 and unlimited.json()['echo_max_ms'] == 0, (
                unlimited.status_code, unlimited.text[:300])
            short = await rest.post('/research', json={'question': 'fixture evidence',
                                                       'max_sources': 1, 'max_ms': 500})
            assert short.status_code == 400
            changes = await rest.get('/v2/changelog', params={'since': '1.10.1'})
            assert changes.status_code == 200
            assert changes.json()['path'] == '/v2/changelog?since=1.10.1'
            too_many = await rest.post('/search', json={'query': 'fixture', 'limit': 16})
            assert too_many.status_code == 400
            # The gateway's own answers (errors, /health) carry the header too.
            assert too_many.headers.get('X-Dethrottled-Version') == 'older-backend-fixture'
            # The skill the running build ships, as text, with its hash (1.10).
            skill = await rest.get('/skill')
            assert skill.status_code == 200 and skill.text == SKILL_FIXTURE
            assert skill.headers['content-type'].startswith('text/markdown')
            assert skill.headers.get('X-Dethrottled-Skill-Sha256') == 'fixture-skill-sha'
            own = await rest.get('/health')
            assert own.headers.get('X-Dethrottled-Version') == 'older-backend-fixture'
            assert own.headers.get('X-Dethrottled-Adapter-Version') == __version__
            private = await rest.post('/fetch', json={'urls': ['http://127.0.0.1/']})
            assert private.status_code == 400
            assert private.json()['error'] == 'public HTTP(S) URLs required'
            # A dead domain is told apart from a private address (1.11).
            dead = await rest.post('/fetch', json={'urls': ['https://zz-dead.invalid/']})
            assert dead.status_code == 400 and dead.json()['error'] == 'host does not resolve'
            # One page as {"url": ...}, as the API and MCP accept (1.9.4/1.9.5).
            single = await rest.post('/fetch', json={'url': 'https://93.184.216.34/a',
                                                     'max_chars': 1000})
            assert single.status_code == 200, single.text
            assert single.json()[0]['echo_urls'] == ['https://93.184.216.34/a']
            # The API's build header survives the gateway hop.
            assert single.headers.get('X-Dethrottled-Version') == 'fixture-version'
            crawl = await rest.post('/site/crawl', json={'url': 'https://93.184.216.34/',
                                                         'mode': 'map'})
            assert crawl.status_code == 200 and crawl.json()['echo_urls'] == [
                'https://93.184.216.34/']
            private_one = await rest.post('/fetch', json={'url': 'http://127.0.0.1/'})
            assert private_one.status_code == 400
        # Catch a backend replacement without restarting the bridge.
        IDENTITY['version'] = __version__
        await asyncio.sleep(10.1)
        assert (await http.get('/health')).json()['backend']['status'] == 'match'
        replacement = registry.with_suffix('.new')
        replacement.write_text(json.dumps({'tokens': []}))
        replacement.replace(registry)
        assert (await http.post('/mcp', headers=headers, json={})).status_code == 401
        print(json.dumps({'passed': True, 'application_version': __version__,
                          'sdk_version': health['sdk_version'], 'tools': len(listing.tools),
                          'strict_arguments': True, 'private_targets_rejected': True,
                          'authentication_and_revocation': True, 'search_results': 15,
                          'research_sources': 20, 'research_facets': 10,
                          'large_read_fact': True, 'backend_mismatch_then_match': True,
                          'rest_coverage_and_policy': True, 'native_images_preserved': True,
                          'compact_bytes_8_rows': compact_bytes,
                          'equivalent_pretty_bytes_8_rows': pretty_bytes}))


async def verify_profile(url, token, profile):
    """A second adapter process per profile: its tool names, and next_actions it can call."""
    headers = {'Authorization': 'Bearer ' + token}
    async with streamablehttp_client(url + '/mcp', headers=headers) as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            assert names == PROFILES[profile], (profile, names ^ PROFILES[profile])
            read_one = await client.call_tool('fetch', {'url': 'https://93.184.216.34/'})
            follow = json.loads(read_one.content[0].text)['workflow']['next_actions'][0]
            expected = ('document', {'action': 'read', 'document_id': 'doc_fixture',
                                     'offset': 12000})
            assert (follow['tool'], follow['arguments']) == expected, follow
            again = await client.call_tool(follow['tool'], follow['arguments'])
            assert not again.isError, again


def main():
    lock = Path(__file__).with_name('requirements.txt')
    pins = [line.split('==') for line in lock.read_text().splitlines() if '==' in line]
    assert pins and all(version(name) == pinned for name, pinned in pins)
    subprocess.run([sys.executable, '-m', 'pip', 'check'], check=True,
                   capture_output=True, text=True)
    with tempfile.TemporaryDirectory(prefix='adapter-verification-') as directory:
        root = Path(directory)
        token = secrets.token_urlsafe(32)
        registry = root / 'tokens.json'
        registry.write_text(json.dumps({'tokens': [{
            'sha256': hashlib.sha256(token.encode()).hexdigest(),
            'scopes': ['web', 'drive', 'corpus']}]}))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            rest_port = sock.getsockname()[1]
        url = f'http://127.0.0.1:{port}'
        rest_url = f'http://127.0.0.1:{rest_port}'
        env = dict(os.environ, DETHROTTLED_TOKEN_REGISTRY=str(registry),
                   DETHROTTLED_ADMISSION_DB=str(root / 'admission.sqlite'),
                   MCP_BACKEND_URL=f'http://127.0.0.1:{backend.server_port}',
                   MCP_ALLOWED_HOSTS='127.0.0.1:*,localhost:*')
        with (root / 'server.log').open('w+') as log:
            process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'server:app',
                                        '--host', '127.0.0.1', '--port', str(port)],
                                       env=env, stdout=log, stderr=log)
            rest_process = subprocess.Popen([
                sys.executable, '-m', 'uvicorn', 'public_gateway:app',
                '--host', '127.0.0.1', '--port', str(rest_port)],
                env=env, stdout=log, stderr=log)
            profile_processes = {}
            for profile in ('core',):
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0))
                    profile_port = sock.getsockname()[1]
                profile_processes[profile] = (f'http://127.0.0.1:{profile_port}', subprocess.Popen(
                    [sys.executable, '-m', 'uvicorn', 'server:app', '--host', '127.0.0.1',
                     '--port', str(profile_port)],
                    env=dict(env, MCP_TOOL_PROFILE=profile), stdout=log, stderr=log))
            try:
                for _ in range(100):
                    try:
                        if all(httpx.get(base + '/health', timeout=1).status_code == 200
                               for base in [url, rest_url, *(u for u, _ in
                                                             profile_processes.values())]):
                            break
                    except httpx.HTTPError:
                        pass
                    if process.poll() is not None:
                        raise RuntimeError('adapter exited before readiness')
                    time.sleep(.1)
                else:
                    raise RuntimeError('adapter readiness timeout')
                # Before verify(): it ends by rotating the registry, revoking this token.
                for profile, (profile_url, _) in profile_processes.items():
                    asyncio.run(verify_profile(profile_url, token, profile))
                asyncio.run(verify(url, rest_url, token, registry))
                log.flush()
                assert 'backend identity mismatch' in (root / 'server.log').read_text()
            except BaseException:
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                process.terminate()
                process.wait(timeout=15)
                rest_process.terminate()
                rest_process.wait(timeout=15)
                for _, profile_process in profile_processes.values():
                    profile_process.terminate()
                    profile_process.wait(timeout=15)
                backend.shutdown()


if __name__ == '__main__':
    main()
