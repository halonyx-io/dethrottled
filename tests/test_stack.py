"""Lifecycle safety and archive validation without Docker or network access."""
import hashlib
import io
import json
import tarfile

import pytest

from dethrottled import stack


def test_project_cannot_escape_state_directory(monkeypatch, tmp_path):
    monkeypatch.setenv('DETHROTTLED_STACK_HOME', str(tmp_path))
    assert stack.stack_root('test-project') == tmp_path / 'test-project'
    for value in ('../production', '/tmp/x', 'UPPERCASE', '', 'a' * 57):
        with pytest.raises(stack.StackError):
            stack.stack_root(value)


def test_parent_compose_environment_and_secrets_are_not_inherited(monkeypatch):
    monkeypatch.setenv('COMPOSE_FILE', '/private/production.yml')
    monkeypatch.setenv('DETHROTTLED_EXA_API_KEY', 'private-secret')
    monkeypatch.setenv('DETHROTTLED_ADBLOCK', '0')
    env = stack.clean_environment(19087)
    assert 'COMPOSE_FILE' not in env and 'DETHROTTLED_EXA_API_KEY' not in env
    assert env['DETHROTTLED_BIND'] == '127.0.0.1'
    assert env['DETHROTTLED_PORT'] == '19087'
    assert env['DETHROTTLED_ADBLOCK'] == '0'


def test_the_tor_switch_reaches_a_managed_stack(monkeypatch):
    monkeypatch.setenv('DETHROTTLED_TOR', '0')
    assert stack.clean_environment(19087)['DETHROTTLED_TOR'] == '0'


def test_unmanaged_project_is_never_adopted(monkeypatch):
    replies = iter(['container-id', json.dumps([{'Config': {'Labels': {}}}])])
    monkeypatch.setattr(stack, 'run', lambda *a, **k: next(replies))
    with pytest.raises(stack.StackError, match='unmanaged'):
        stack.containers('production')


def test_down_preserves_data_and_uses_saved_version(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('DETHROTTLED_STACK_HOME', str(tmp_path))
    root = tmp_path / 'test'
    context = root / 'older-version'
    context.mkdir(parents=True)
    (root / 'project.json').write_text(json.dumps({
        'version': 'older-version', 'port': 19087, 'profile': 'media'}))
    (context / 'managed.json').write_text('{}')
    monkeypatch.setattr(stack, 'prerequisites', lambda: None)
    monkeypatch.setattr(stack, 'containers', lambda p: [{'managed': True}])
    calls = []
    monkeypatch.setattr(stack, 'run', lambda cmd, **kw: calls.append(cmd))
    assert stack.main(['down', '--project', 'test']) == 0
    assert calls[0][-3:] == ['--profile', '*', 'down']
    assert '--volumes' not in calls[0] and '-v' not in calls[0]
    assert str(context / 'docker-compose.yml') in calls[0]
    assert json.loads(capsys.readouterr().out)['volumes_preserved'] is True


def test_archive_traversal_is_rejected(monkeypatch, tmp_path):
    resource = tmp_path / '_stack'
    resource.mkdir()
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as archive:
        member = tarfile.TarInfo('../outside')
        member.size = 1
        archive.addfile(member, io.BytesIO(b'x'))
    content = data.getvalue()
    (resource / 'context.tar.gz').write_bytes(content)
    (resource / 'manifest.json').write_text(json.dumps({
        'version': stack.__version__, 'sha256': hashlib.sha256(content).hexdigest()}))
    monkeypatch.setattr(stack, '__file__', str(tmp_path / 'stack.py'))
    with pytest.raises(stack.StackError, match='Unsafe'):
        stack.prepare_context(tmp_path / 'project')
    assert not (tmp_path / 'outside').exists()


def test_missing_docker_is_actionable_and_does_not_install(monkeypatch, capsys):
    monkeypatch.setattr(stack.shutil, 'which', lambda name: None)
    assert stack.main(['up']) == 1
    error = json.loads(capsys.readouterr().err)
    assert 'Docker Engine' in error['error'] and 'No system packages' in error['error']


def test_partial_start_failure_reports_workers(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('DETHROTTLED_STACK_HOME', str(tmp_path))
    monkeypatch.setattr(stack, 'prerequisites', lambda: None)
    monkeypatch.setattr(stack, 'containers', lambda p: [])
    context = tmp_path / 'test' / stack.__version__
    context.mkdir(parents=True)
    monkeypatch.setattr(stack, 'prepare_context', lambda root: context)
    monkeypatch.setattr(stack, 'inspect_status', lambda *a: {
        'ready': False, 'services': {'browser-search': {'state': 'unavailable'}}})

    def fail(*args, **kwargs):
        raise stack.StackError('worker image build failed')

    monkeypatch.setattr(stack, 'run', fail)
    assert stack.main(['up', '--project', 'test', '--port', '19089']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['started'] is False
    assert result['services']['browser-search']['state'] == 'unavailable'
    assert 'image build failed' in result['error']


def test_wrong_container_platform_is_explained_before_build(monkeypatch):
    monkeypatch.setattr(stack.shutil, 'which', lambda name: '/usr/bin/docker')
    monkeypatch.setattr(stack, 'run', lambda *a, **k: json.dumps({'OSType': 'windows'}))
    with pytest.raises(stack.StackError, match='Linux containers'):
        stack.prerequisites()


def test_unsupported_native_architecture_is_explained(monkeypatch):
    monkeypatch.setattr(stack.shutil, 'which', lambda name: '/usr/bin/docker')
    monkeypatch.setattr(stack, 'run', lambda *a, **k: json.dumps({
        'OSType': 'linux', 'Architecture': 'armv7l'}))
    with pytest.raises(stack.StackError, match='AMD64 and ARM64'):
        stack.prerequisites()


def test_port_probe_rejects_live_listener():
    import socket
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        with pytest.raises(stack.StackError, match='in use'):
            stack.check_port(listener.getsockname()[1])


@pytest.mark.skipif(stack.os.name == 'nt', reason='POSIX TIME_WAIT restart semantics')
def test_port_probe_allows_restart_after_closed_connections():
    import socket
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        listener.listen()
        with socket.create_connection(('127.0.0.1', port)) as client:
            accepted, _ = listener.accept()
            accepted.close()
            assert client.recv(1) == b''
    stack.check_port(port)


def test_status_ignores_stale_healthy_flag_on_stopped_container(monkeypatch):
    monkeypatch.setattr(stack, 'containers', lambda _: [{
        'Config': {'Labels': {'com.docker.compose.service': 'dnb'}},
        'State': {'Running': False, 'Status': 'exited', 'Health': {'Status': 'healthy'}},
    }])
    status = stack.inspect_status('test', 19087, 'default')
    assert status['services']['dnb']['state'] == 'unavailable'


def test_up_checks_port_when_only_other_services_exist(monkeypatch, tmp_path):
    monkeypatch.setenv('DETHROTTLED_STACK_HOME', str(tmp_path))
    root = tmp_path / 'test'
    root.mkdir()
    (root / 'project.json').write_text('{"port":19087}')
    monkeypatch.setattr(stack, 'prerequisites', lambda: None)
    monkeypatch.setattr(stack, 'containers', lambda _: [{
        'Config': {'Labels': {'com.docker.compose.service': 'format-worker'}},
        'State': {'Running': True},
    }])

    def busy(port):
        assert port == 19087
        raise stack.StackError('port in use')

    monkeypatch.setattr(stack, 'check_port', busy)
    monkeypatch.setattr(stack, 'prepare_context',
                        lambda _: pytest.fail('occupied port reached setup'))
    assert stack.main(['up', '--project', 'test']) == 1


def test_guided_setup_saves_portable_plan_without_starting(tmp_path, monkeypatch, capsys):
    from dethrottled import guided

    disk = 145 * guided.GIB
    edge = {"cpus": 8, "docker_ram": 11 * guided.GIB, "host_ram": 11 * guided.GIB,
            "available_ram": 6 * guided.GIB, "disk_free": disk, "native": True, "gpu_nodes": []}
    mini = {**edge, "cpus": 16, "docker_ram": 30 * guided.GIB}
    assert guided.recommend(edge, "remote", True, "media") == {
        "concurrency": 1, "threads": 2, "rerank_threads": 4, "ocr_threads": 4,
        "rerank": False, "index": True}
    assert guided.recommend(mini, "remote", True, "media") == {
        "concurrency": 2, "threads": 4, "rerank_threads": 8, "ocr_threads": 8,
        "rerank": False, "index": True}
    hybrid = {**mini, "cpus": 8, "cpu_capacities": [382] * 4 + [889] * 3 + [1024]}
    assert guided.recommend(hybrid, "remote", True, "media") == {
        "concurrency": 1, "threads": 2, "rerank_threads": 4, "ocr_threads": 4,
        "rerank": False, "index": True}
    monkeypatch.setenv("DETHROTTLED_STACK_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(stack, "prerequisites", dict)
    monkeypatch.setattr(stack, "containers", lambda *a, **k: [])
    monkeypatch.setattr(stack, "check_port", lambda _: None)
    monkeypatch.setattr(guided, "inspect", lambda *a: edge)
    original = guided.run_guided
    # The reranker is recommended off (1.11.4), so its thread question is not asked.
    responses = iter(["", "3", "", "", "", "", "", "", "", "", "", "", "y", "n"])
    monkeypatch.setattr(guided, "run_guided",
                        lambda *a: original(*a, ask=lambda _: next(responses)))
    output = tmp_path / "plan.json"
    assert stack.main(["configure", "--project", "guided-test", "--port", "19096",
                       "--profile", "media", "--output", str(output)]) == 0
    assert not (tmp_path / "state").exists()
    plan = guided.load(output)
    assert plan[guided.PLAN_KEY]["profile"] == "media"
    assert plan["services"]["dnb"]["environment"]["DETHROTTLED_RENDER_CONCURRENCY"] == "1"
    api = plan["services"]["dethrottled"]["environment"]
    assert api["DETHROTTLED_RERANK_THREADS"] == api["DETHROTTLED_OCR_THREADS"] == "4"
    assert api["DETHROTTLED_RERANK"] == "0"
    assert api["DETHROTTLED_EMBED_THREADS"] == "2"
    assert plan["services"]["dnb"]["environment"]["DETHROTTLED_BROWSER_NETWORK"] == "native"
    assert "authenticated REST/MCP separately" in capsys.readouterr().out

    context = tmp_path / "state" / "guided-test" / stack.__version__
    context.mkdir(parents=True)
    monkeypatch.setattr(stack, "prepare_context", lambda _: context)
    monkeypatch.setattr(stack, "run", lambda *a, **k: None)
    monkeypatch.setattr(stack, "inspect_status", lambda *a: {
        "selected_services": ["dnb"], "services": {"dnb": {"state": "ready"}}})
    assert stack.main(["up", "--config", str(output)]) == 0
    applied = json.loads((context / "managed.json").read_text())
    assert applied["services"]["dnb"]["environment"] == plan["services"]["dnb"]["environment"]
    settings = json.loads((context.parent / "project.json").read_text())
    assert settings["port"] == 19096 and settings["guided"] == plan


def test_a_lite_plan_turns_off_optional_work_and_round_trips(tmp_path, monkeypatch):
    """1.11.4: Lite is one answer; the API surface is unchanged, only work is skipped."""
    from dethrottled import guided

    small = {"cpus": 4, "docker_ram": 6 * guided.GIB, "host_ram": 6 * guided.GIB,
             "available_ram": 5 * guided.GIB, "disk_free": 100 * guided.GIB,
             "native": True, "gpu_nodes": []}
    monkeypatch.setenv("DETHROTTLED_STACK_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(stack, "prerequisites", dict)
    monkeypatch.setattr(stack, "containers", lambda *a, **k: [])
    monkeypatch.setattr(stack, "check_port", lambda _: None)
    monkeypatch.setattr(guided, "inspect", lambda *a: small)
    original = guided.run_guided
    # Lite is recommended under 8 GiB: Enter accepts it; then usage, host,
    # render slots, threads, OCR threads, network, save.
    responses = iter(["", "", "", "", "", "", "", "y", "n"])
    monkeypatch.setattr(guided, "run_guided",
                        lambda *a: original(*a, ask=lambda _: next(responses)))
    output = tmp_path / "lite.json"
    assert stack.main(["configure", "--project", "lite-test", "--output", str(output)]) == 0
    plan = guided.load(output)
    api = plan["services"]["dethrottled"]["environment"]
    assert plan[guided.PLAN_KEY]["shape"] == "lite"
    assert plan[guided.PLAN_KEY]["profile"] == "default"
    assert (api["DETHROTTLED_RERANK"], api["DETHROTTLED_CORPUS_AUTOINDEX"],
            api["DETHROTTLED_MULTILINGUAL_CORPUS"], api["DETHROTTLED_TOR"]) == ("0",) * 4
    assert plan["services"]["tor"] == {"profiles": ["tor"]}
    # The three ways to choose Lite apply the same settings.
    assert {k: api[k] for k in guided.LITE_SETTINGS} == guided.LITE_SETTINGS


def test_a_plan_saved_as_light_before_1_14_still_loads_as_lite(tmp_path):
    from dethrottled import guided

    old = guided.override("p", 8787, "default", 1, 2, False, False, None, rerank_threads=4,
                          shape="light", multilingual=False, tor=False)
    path = tmp_path / "light.json"
    path.write_text(json.dumps(old))
    assert guided.load(path) == old
    assert guided.shape_name(old[guided.PLAN_KEY]["shape"]) == "lite"


def test_the_lite_overlay_matches_stack_up_lite():
    """docker-compose.lite.yml and `stack up --lite` must stay the same shape."""
    import re
    from pathlib import Path

    from dethrottled import guided
    text = (Path(__file__).parents[1] / "docker-compose.lite.yml").read_text()
    body = [line for line in text.splitlines() if line and not line.startswith("#")]
    # No YAML parser in the test dependencies: the overlay is small and flat.
    settings = dict(re.findall(r'^      (DETHROTTLED_\w+): "(\d)"$', text, re.M))
    assert settings == guided.LITE_SETTINGS
    assert body == ["services:", "  dethrottled:", "    environment:",
                    *[f'      {k}: "{v}"' for k, v in guided.LITE_SETTINGS.items()],
                    "  tor:", '    profiles: ["tor"]']


def test_stack_up_lite_and_full(monkeypatch, tmp_path):
    from dethrottled import guided
    monkeypatch.setattr(guided, 'automatic', lambda *a: {})
    calls, context = _up_with(monkeypatch, tmp_path, ['--lite'])
    managed = json.loads((context / 'managed.json').read_text())['services']
    assert managed['dethrottled']['environment'] == guided.LITE_SETTINGS
    assert managed['tor']['profiles'] == ['tor']
    saved = json.loads((tmp_path / 'test' / 'project.json').read_text())
    assert saved['shape'] == 'lite' and saved['profile'] == 'default'
    # A later `stack up` with no flag keeps Lite; --full switches back.
    _up_with(monkeypatch, tmp_path, [], reuse=True)
    managed = json.loads((context / 'managed.json').read_text())['services']
    assert managed['dethrottled'].get('environment') == guided.LITE_SETTINGS
    _up_with(monkeypatch, tmp_path, ['--full'], reuse=True)
    managed = json.loads((context / 'managed.json').read_text())['services']
    assert 'environment' not in managed['dethrottled'] and 'profiles' not in managed['tor']
    saved = json.loads((tmp_path / 'test' / 'project.json').read_text())
    assert saved['shape'] == 'full'


def test_lite_refuses_speech_and_other_actions(monkeypatch, tmp_path, capsys):
    from dethrottled import guided
    monkeypatch.setattr(guided, 'automatic', lambda *a: {})
    with pytest.raises(AssertionError):
        _up_with(monkeypatch, tmp_path, ['--lite', '--profile', 'media'])
    assert 'speech' in capsys.readouterr().err
    monkeypatch.setattr(stack, 'prerequisites', lambda: None)
    assert stack.main(['status', '--lite']) == 1
    assert '--lite and --full are supported by stack up' in capsys.readouterr().err


def test_status_expects_tor_only_when_it_runs(monkeypatch):
    monkeypatch.setattr(stack, 'containers', lambda p: [])
    full = stack.inspect_status('p', 19087, 'default', tor=True, shape='full')
    lite = stack.inspect_status('p', 19087, 'default', tor=False, shape='lite')
    assert 'tor' in full['selected_services'] and 'tor' not in lite['selected_services']
    assert full['shape'] == 'full' and lite['shape'] == 'lite'


def test_a_plan_saved_before_light_existed_still_loads(tmp_path):
    from dethrottled import guided

    old = guided.override("p", 8787, "default", 1, 2, True, True, None, rerank_threads=4)
    assert "shape" not in old[guided.PLAN_KEY] and "tor" not in old["services"]
    path = tmp_path / "old.json"
    path.write_text(json.dumps(old))
    assert guided.load(path) == old
    bad = json.loads(path.read_text())
    bad["services"]["dethrottled"]["environment"]["DETHROTTLED_TOR"] = "maybe"
    path.write_text(json.dumps(bad))
    with pytest.raises(ValueError):
        guided.load(path)


def test_guided_setup_detects_the_machines_timezone_and_language(monkeypatch):
    from dethrottled import guided

    monkeypatch.setenv("TZ", "Asia/Kuala_Lumpur")
    monkeypatch.setenv("LANG", "en_GB.UTF-8")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    assert guided.host_timezone() == "Asia/Kuala_Lumpur"
    assert guided.host_language() == "en_GB.UTF-8"
    monkeypatch.setenv("LANG", "C.UTF-8")
    assert guided.host_language() is None


def test_a_guided_plan_carries_and_validates_browser_identity(tmp_path):
    from dethrottled import guided

    plan = guided.override("p", 8787, "default", 1, 2, True, True,
                           {"path": "/dev/dri/renderD128", "gid": 991,
                            "card": "/dev/dri/card0", "card_gid": 44}, rerank_threads=2,
                           timezone="Asia/Kuala_Lumpur", lang="en_GB.UTF-8", network="gate")
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    assert guided.load(path) == plan
    env = plan["services"]["dnb"]["environment"]
    assert env["DETHROTTLED_BROWSER_GRAPHICS"] == "auto"
    assert env["DETHROTTLED_BROWSER_NETWORK"] == "gate"
    assert plan["services"]["dnb"]["devices"] == ["/dev/dri/renderD128", "/dev/dri/card0"]
    assert plan["services"]["dnb"]["group_add"] == ["991", "44"]
    env["DETHROTTLED_BROWSER_TIMEZONE"] = "Asia/Kuala_Lumpur; rm -rf /"
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError):
        guided.load(path)


def test_stack_up_without_a_plan_applies_only_what_is_true_of_the_machine(monkeypatch):
    from dethrottled import guided

    machine = {"native": True, "timezone": "Europe/London", "lang": "en_GB.UTF-8",
               "gpu_nodes": [{"path": "/dev/dri/renderD128", "gid": 991, "accessible": True,
                              "card": "/dev/dri/card0", "card_gid": 44}]}
    monkeypatch.setattr(guided, "inspect", lambda *a: machine)
    monkeypatch.delenv("DETHROTTLED_GPU", raising=False)
    dnb = guided.automatic({}, None)
    assert dnb["devices"] == ["/dev/dri/renderD128", "/dev/dri/card0"]
    assert dnb["group_add"] == ["991", "44"]
    assert dnb["environment"] == {"DETHROTTLED_BROWSER_TIMEZONE": "Europe/London",
                                  "DETHROTTLED_BROWSER_LANG": "en_GB.UTF-8",
                                  "DETHROTTLED_BROWSER_GRAPHICS": "auto"}
    monkeypatch.setenv("DETHROTTLED_GPU", "off")
    assert "devices" not in guided.automatic({}, None)
    machine.update(native=False, timezone=None, lang=None)
    monkeypatch.delenv("DETHROTTLED_GPU")
    assert guided.automatic({}, None) == {}


def _up_with(monkeypatch, tmp_path, argv, images='', engine=None,
             services='dethrottled\ndnb\nsearxng\nformat-worker\ntor\n', reuse=False):
    """Run `stack up` with Docker stubbed; return every command it ran."""
    monkeypatch.setenv('DETHROTTLED_STACK_HOME', str(tmp_path))
    monkeypatch.setattr(stack, 'prerequisites', lambda: engine)
    monkeypatch.setattr(stack, 'containers', lambda *a, **k: [])
    monkeypatch.setattr(stack, 'check_port', lambda port: None)
    context = tmp_path / 'test' / stack.__version__
    context.mkdir(parents=True, exist_ok=reuse)
    monkeypatch.setattr(stack, 'prepare_context', lambda root: context)
    monkeypatch.setattr(stack, 'inspect_status', lambda *a: {
        'selected_services': ['dnb'], 'services': {'dnb': {'state': 'ready'}}})
    calls = []

    def run(args, **kwargs):
        calls.append(list(args))
        if args[:3] == ['docker', 'image', 'ls']:
            return images
        if args[-2:] == ['config', '--services']:
            return services
        if args[:3] == ['docker', 'image', 'rm'] and 'in-use' in args[3]:
            raise stack.StackError('image is being used by a running container')
        return ''

    monkeypatch.setattr(stack, 'run', run)
    assert stack.main(['up', '--project', 'test', *argv]) == 0
    return calls, context


def test_stack_up_downloads_the_prebuilt_images_then_builds_only_what_is_missing(
        monkeypatch, tmp_path):
    """1.12.0: the release's images come from GHCR; a failed download is not fatal."""
    calls, context = _up_with(monkeypatch, tmp_path, [])
    compose = [c for c in calls if c[:2] == ['docker', 'compose']]
    assert compose[0][-2:] == ['pull', '--ignore-pull-failures']
    assert compose[1][-2:] == ['up', '-d'] and '--build' not in compose[1]
    managed = json.loads((context / 'managed.json').read_text())
    # The bundled Compose file's ghcr.io names are kept, not replaced.
    assert all('image' not in s for s in managed['services'].values())


def test_stack_up_build_builds_every_image_from_the_bundled_sources(monkeypatch, tmp_path):
    calls, _ = _up_with(monkeypatch, tmp_path, ['--build'])
    compose = [c for c in calls if c[:2] == ['docker', 'compose']]
    assert len(compose) == 1 and compose[0][-3:] == ['up', '-d', '--build']


def test_build_is_refused_outside_stack_up(monkeypatch, capsys):
    monkeypatch.setattr(stack, 'prerequisites', lambda: None)
    assert stack.main(['status', '--build']) == 1
    assert '--build is supported by stack up' in capsys.readouterr().err


def test_the_image_registry_choice_reaches_a_managed_stack(monkeypatch):
    monkeypatch.setenv('DETHROTTLED_IMAGE_REGISTRY', '')
    monkeypatch.setenv('DETHROTTLED_SECRET', 'x')
    env = stack.clean_environment(8787)
    assert env['DETHROTTLED_IMAGE_REGISTRY'] == '' and 'DETHROTTLED_SECRET' not in env


def test_amd64_is_told_the_browser_image_is_built_locally(monkeypatch, tmp_path, capsys):
    """1.12.0: dnb is published for ARM64 only, since on AMD64 it contains Chrome."""
    from dethrottled import guided
    monkeypatch.setattr(guided, 'automatic', lambda *a: {})
    engine = {'Architecture': 'x86_64', 'NCPU': 4, 'MemTotal': 8 * 1024**3}
    _up_with(monkeypatch, tmp_path, [], engine=engine)
    assert 'browser image is built here' in capsys.readouterr().err
    _up_with(monkeypatch, tmp_path / 'arm', [], engine={**engine, 'Architecture': 'aarch64'})
    assert 'browser image is built here' not in capsys.readouterr().err


def test_amd64_builds_the_browser_image_instead_of_asking_the_registry(monkeypatch, tmp_path):
    """1.12.1: no AMD64 dnb image is published, so it is never pulled there."""
    from dethrottled import guided
    monkeypatch.setattr(guided, 'automatic', lambda *a: {})
    engine = {'Architecture': 'x86_64', 'NCPU': 4, 'MemTotal': 8 * 1024**3}
    calls, _ = _up_with(monkeypatch, tmp_path, [], engine=engine)
    compose = [c for c in calls if c[:2] == ['docker', 'compose'] and 'config' not in c]
    pull = next(c for c in compose if 'pull' in c)
    assert 'dnb' not in pull and {'dethrottled', 'tor', 'searxng'} <= set(pull)
    assert any(c[-2:] == ['build', 'dnb'] for c in compose)
    assert compose[-1][-2:] == ['up', '-d']
    calls, _ = _up_with(monkeypatch, tmp_path / 'arm', [],
                        engine={**engine, 'Architecture': 'aarch64'})
    compose = [c for c in calls if c[:2] == ['docker', 'compose']]
    assert compose[0][-2:] == ['pull', '--ignore-pull-failures']
    assert not any('build' in c for c in compose)


def test_guided_setup_can_start_the_stack_it_planned(tmp_path, monkeypatch):
    from dethrottled import guided

    small = {"cpus": 4, "docker_ram": 6 * guided.GIB, "host_ram": 6 * guided.GIB,
             "available_ram": 5 * guided.GIB, "disk_free": 100 * guided.GIB,
             "native": True, "gpu_nodes": []}
    monkeypatch.setenv("DETHROTTLED_STACK_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(stack, "prerequisites", dict)
    monkeypatch.setattr(stack, "containers", lambda *a, **k: [])
    monkeypatch.setattr(stack, "check_port", lambda _: None)
    monkeypatch.setattr(guided, "inspect", lambda *a: small)
    output = tmp_path / "plan.json"
    output.write_text("{}")  # an older file: replaced only after a yes
    original = guided.run_guided
    responses = iter(["", "", "", "", "", "", "", "y", "y", "y"])
    monkeypatch.setattr(guided, "run_guided",
                        lambda *a: original(*a, ask=lambda _: next(responses)))
    started = []
    real_main = stack.main
    monkeypatch.setattr(stack, "main", lambda argv: started.append(argv) or 0)
    assert real_main(["configure", "--project", "start-test", "--output", str(output)]) == 0
    assert started == [["up", "--config", str(output), "--timeout", "180"]]
    assert guided.load(output)[guided.PLAN_KEY]["shape"] == "lite"
