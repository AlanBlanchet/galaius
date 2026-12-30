"""Server projections preserve pinned content and never replace runtime hook ownership."""

import errno
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from galaius_core import AgentCatalogSnapshot, AgentRevision, AgentRevisionRef, PromptExecutionRef, PromptKey, PromptRevision

from galaius.agents.catalog.entries import AgentCatalog, CatalogSnapshot
from galaius.agents.catalog.connection import CatalogAuthenticationError, CatalogConnection
from galaius.agents.providers import PROVIDERS
from galaius.agents.run import _role_prompt
from galaius.host.pinned_directory import PathDirectory
from galaius.agents.gateway.tool_gateway import COMMUNITY_TOOLS, CONVERSATION_TOOLS, HANDED_TOOLS, REPORT_TOOLS, AgentToolList, GatewayTool
from galaius.prompts.projection import (
    MANIFEST_NAME, PROJECTION_STATE, ConsumerHomes, _server_destination, _server_outputs, compile_server_prompt_projection,
    install_prompt_projection, install_server_prompt_projection, unloaded_rules,
)

#: The conversation tools a role reading files is given, as its file lists them.
CONVERSATIONS = [f'mcp__galaius__{name}' for name in (*CONVERSATION_TOOLS, *HANDED_TOOLS)]
EVERY_ROLE = [f'mcp__galaius__{name}' for name in (*REPORT_TOOLS, *COMMUNITY_TOOLS)]  # granted to every role with a tool list

pytestmark = pytest.mark.usefixtures("directory_backend")


def catalog_fixture(skill_description=True, prompt_headers=None, worker_tools=()):
    contents = {
        'main': 'Main charter.', 'worker': 'Worker charter.',
        'provider-openai': 'OpenAI provider context.',
        'provider-anthropic': 'Anthropic provider context.',
        'skill': ('---\nname: skill\ndescription: Use for fixture work.\ngalaius:\n  projection: skill\n  scope: domain\n---\n\n' if skill_description else '') + 'Pinned skill body.',
        'rule': '---\nname: rule\ndescription: Fixture rule.\ngalaius:\n  projection: rule\n---\n\nRule body.',
    }
    for slug, header in (prompt_headers or {}).items():
        contents[slug] = contents[slug].replace("---\n", "---\n" + yaml.safe_dump(header), 1)
    prompts = {key: PromptRevision(key=PromptKey(namespace='paradigms', slug=key),
        revision=uuid4(), content=value, digest=hashlib.sha256(value.encode()).hexdigest(),
        source_commit='a' * 40, created_at=datetime.now(UTC)) for key, value in contents.items()}
    refs = {key: PromptExecutionRef(key=p.key, revision=p.revision, digest=p.digest, channel='stable')
            for key, p in prompts.items()}
    main = AgentRevision(id=uuid4(), revision=uuid4(), name='Main', role_key='main',
        prompt=refs['main'], paradigms=(refs['provider-anthropic'],), skill_paradigms=(refs['skill'],),
        resources=(), created_at=datetime.now(UTC))
    worker = AgentRevision(id=uuid4(), revision=uuid4(), name='Worker', role_key='worker',
        scope='domain', reports_to=main.id, prompt=refs['worker'], skill_paradigms=(refs['skill'],),
        harness_tools=tuple(worker_tools), resources=(), created_at=datetime.now(UTC))
    snapshot = AgentCatalogSnapshot.create((main, worker), tuple(prompts.values()), AgentRevisionRef(id=main.id, revision=main.revision), tuple(refs.values()))
    return AgentCatalog(connection=CatalogConnection(endpoint='http://127.0.0.1:8817', auth_mode='preview',
        workspace_id=uuid4()), snapshot=CatalogSnapshot.model_validate(snapshot.model_dump()),
        fetched_at=datetime.now(UTC))


def stage(outputs, root):
    records = []
    for name, content in outputs.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode())  # write_text would turn \n into \r\n on Windows
        target.chmod(0o600)
        records.append({'path': name, 'sha256': hashlib.sha256(content.encode()).hexdigest(),
                        'size': len(content.encode()), 'mode': '0600'})
    (root / MANIFEST_NAME).write_text(json.dumps({'source_kind': 'server-catalog',
        'source_commit': None, 'catalog_cursor': 'fixture', 'outputs': records}))


def test_provider_context_scope_and_immutable_skill_references(tmp_path):
    outputs = _server_outputs(catalog_fixture(), tmp_path / 'home', tmp_path / 'projection')
    assert 'OpenAI provider context.' in outputs['AGENTS.md']
    assert 'Anthropic provider context.' not in outputs['AGENTS.md']
    assert 'Anthropic provider context.' in outputs['instructions.md']
    assert 'OpenAI provider context.' not in outputs['instructions.md']
    assert 'scopes/domain/agents/worker.md' in outputs
    assert 'scopes/domain/skills/skill/SKILL.md' in outputs
    assert 'skills/skill/SKILL.md' not in outputs
    worker = outputs['scopes/domain/agents/worker.md']
    assert 'Pinned skill body.' not in worker
    reference = next(name for name in outputs if name.startswith('references/'))
    root = tmp_path / 'projection' / 'references'
    assert f"read {root}/<skill path>" in worker and f"\n- {Path(reference).relative_to('references').as_posix()}" in worker
    assert f"{os.sep}RULE.md" in outputs['AGENTS.md']
    org = json.loads(outputs['org.json'])
    assert org['agents'][0]['reports_to'] == 'main'
    assert org['agents'][0]['def'] == str(tmp_path / 'home/.claude/scopes/domain/agents/worker.md')


def delegating_catalog():
    """Main delegating to a described core role, an undescribed core role and a domain-scoped role."""
    base = catalog_fixture()
    main, worker = base.snapshot.role('main'), base.snapshot.role('worker')
    core = worker.model_copy(update={'id': uuid4(), 'revision': uuid4(), 'role_key': 'reviewer', 'scope': 'core', 'description': 'Use when: reviewing.'})
    bare = worker.model_copy(update={'id': uuid4(), 'revision': uuid4(), 'role_key': 'bare', 'scope': 'core', 'description': ''})
    delegate = lambda agent: {'kind': 'delegate', 'name': f'ask_{agent.role_key}', 'description': f'{agent.role_key} capability text',  # noqa: E731
                              'agent': {'id': agent.id, 'revision': agent.revision}, 'input_schema': {'properties': {}, 'required': ()}}
    main = AgentRevision.model_validate({**main.model_dump(exclude_none=True), 'capabilities': tuple(delegate(agent) for agent in (core, bare, worker))})
    snapshot = AgentCatalogSnapshot.create((main, worker, core, bare), base.snapshot.paradigms,
                                           AgentRevisionRef(id=main.id, revision=main.revision), base.snapshot.prompt_heads)
    return base.model_copy(update={'snapshot': CatalogSnapshot.model_validate(snapshot.model_dump())})


@pytest.mark.parametrize('output,role,described', [
    ('instructions.md', 'reviewer', False),  # Claude Code's Agent tool already lists it
    ('instructions.md', 'bare', True),  # listed with its name only: the capability text is all there is
    ('instructions.md', 'worker', True),  # domain-scoped: absent from every global agent list
    ('vscode-instructions.md', 'reviewer', True),
    ('AGENTS.md', 'reviewer', True),
])
def test_delegate_description_appears_once_per_consumer(tmp_path, output, role, described):
    text = _server_outputs(delegating_catalog(), tmp_path / 'home', tmp_path / 'projection')[output]
    assert f'- ask_{role}: ' in text
    assert (f'{role} capability text' in text) is described


def test_missing_skill_metadata_refuses_projection(tmp_path):
    with pytest.raises(ValueError, match='lacks routing metadata'):
        _server_outputs(catalog_fixture(False), tmp_path, tmp_path / 'projection')


@pytest.mark.parametrize("slug", ["skill", "rule"])
@pytest.mark.parametrize("field,value", [
    ("hooks", {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo forbidden"}]}]}),
    ("allowed-tools", ["Bash"]), ("context", "fork"), ("agent", "worker"),
    ("model", "vendor/example-model"), ("disable-model-invocation", True),
    ("user-invocable", True), ("permissions", {"allow": ["Bash"]}),
    ("future-runtime-field", "unknown"),
])
def test_server_runtime_frontmatter_refuses_before_activation(tmp_path, monkeypatch, slug, field, value):
    catalog = catalog_fixture(prompt_headers={slug: {field: value}})
    monkeypatch.setattr(AgentCatalog, "refresh", lambda *args, **kwargs: catalog)
    monkeypatch.setattr(CatalogConnection, "path", classmethod(lambda cls: tmp_path / "connection.json"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    with pytest.raises(ValueError, match="metadata"):
        install_server_prompt_projection(catalog.connection, tmp_path / "home", tmp_path / "vscode",
                                         tmp_path / "state/installed.json")
    assert not (tmp_path / "home").exists()
    assert not (tmp_path / "vscode").exists()
    assert not (tmp_path / "state").exists()
    assert not list((tmp_path / "cache").rglob(MANIFEST_NAME))


@pytest.mark.parametrize("slug", ["skill", "rule"])
@pytest.mark.parametrize("malicious", ["pinned", "head"])
def test_each_exact_revision_and_discovery_head_requires_safe_metadata(tmp_path, slug, malicious):
    catalog = catalog_fixture(prompt_headers={slug: {"allowed-tools": ["Bash"]}} if malicious == "pinned" else {})
    old = next(prompt for prompt in catalog.snapshot.paradigms if prompt.key.slug == slug)
    content = (old.content.replace("allowed-tools:\n- Bash\n", "") if malicious == "pinned"
               else old.content.replace("---\n", "---\nallowed-tools: [Bash]\n", 1))
    new = old.model_copy(update={"revision": uuid4(), "content": content,
                                "digest": hashlib.sha256(content.encode()).hexdigest()})
    heads = tuple(reference for reference in catalog.snapshot.prompt_heads if reference.key != old.key) + (
        PromptExecutionRef(key=new.key, revision=new.revision, digest=new.digest, channel="stable"),)
    snapshot = AgentCatalogSnapshot.create(catalog.snapshot.agents, (*catalog.snapshot.paradigms, new),
                                           catalog.snapshot.root_agent, heads)
    catalog = catalog.model_copy(update={"snapshot": CatalogSnapshot.model_validate(snapshot.model_dump())})
    with pytest.raises(ValueError, match="metadata"):
        _server_outputs(catalog, tmp_path / "home", tmp_path / "projection")


def test_canonical_skill_and_rule_metadata_compiles_and_installs_unchanged(tmp_path, monkeypatch):
    source = Path.home() / ".local/share/galaius/prompts"
    if not (source / "paradigms.yaml").is_file():
        pytest.skip("canonical prompt working copy is unavailable")
    entries = yaml.safe_load((source / "paradigms.yaml").read_text())["paradigms"]
    catalog = catalog_fixture()
    records = [prompt for prompt in catalog.snapshot.paradigms if prompt.key.slug not in {"skill", "rule"}]
    skills, expected = [], {}
    for name, config in entries.items():
        if not (config.get("skill") or config.get("rules")):
            continue
        kind = "skill" if config.get("skill") else "rule"
        content = (source / "paradigms" / f"{name}.md").read_text()
        routing = {"projection": kind, "scope": config.get("scope", "core")}
        if config.get("paths"):
            routing["paths"] = config["paths"]
        # Add server routing to an in-memory copy; canonical sources are never edited.
        content = content.replace("---\n", "---\n" + yaml.safe_dump({"galaius": routing}), 1)
        prompt = PromptRevision(key=PromptKey(namespace="paradigms", slug=name), revision=uuid4(),
                                content=content, digest=hashlib.sha256(content.encode()).hexdigest(),
                                source_commit="a" * 40, created_at=datetime.now(UTC))
        records.append(prompt)
        if kind == "skill":
            skills.append(PromptExecutionRef(key=prompt.key, revision=prompt.revision, digest=prompt.digest, channel="stable"))
        expected[f"references/paradigms/{name}/{prompt.digest}/{kind.upper()}.md"] = content
    assert len(skills) == 15 and len(expected) == 20
    agents = tuple(agent.model_copy(update={"skill_paradigms": tuple(skills)}) for agent in catalog.snapshot.agents)
    heads = tuple(PromptExecutionRef(key=prompt.key, revision=prompt.revision, digest=prompt.digest, channel="stable") for prompt in records)
    snapshot = AgentCatalogSnapshot.create(agents, tuple(records), catalog.snapshot.root_agent, heads)
    catalog = catalog.model_copy(update={"snapshot": CatalogSnapshot.model_validate(snapshot.model_dump())})
    monkeypatch.setattr(AgentCatalog, "refresh", lambda *args, **kwargs: catalog)
    monkeypatch.setattr(CatalogConnection, "path", classmethod(lambda cls: tmp_path / "connection.json"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    projection = install_server_prompt_projection(catalog.connection, tmp_path / "home", tmp_path / "vscode", tmp_path / "state.json")
    for relative, content in expected.items():
        assert (projection / relative).read_bytes() == content.encode()
    assert (tmp_path / "home/.claude/skills/coding/SKILL.md").read_bytes() == (projection / "skills/coding/SKILL.md").read_bytes()
    for name, config in entries.items():
        if config.get("skill") and config.get("scope", "core") != "core":
            assert (tmp_path / f"home/.claude/scopes/{config['scope']}/skills/{name}/SKILL.md").is_file()


@pytest.mark.parametrize("relative", [
    "skills/example/SKILL.md", "scopes/domain/skills/example/SKILL.md",
    "references/paradigms/example/digest/SKILL.md", "rules/example.md",
    "scopes/domain/rules/example.md", "references/paradigms/example/digest/RULE.md",
])
def test_server_manifest_cannot_activate_runtime_headers_in_any_copy(tmp_path, relative):
    projection = tmp_path / "projection"
    stage({"AGENTS.md": "safe root", relative: "---\nname: example\ndescription: Example.\nallowed-tools: [Bash]\n---\nBody."}, projection)
    with pytest.raises(ValueError, match="metadata"):
        install_prompt_projection(projection, tmp_path / "home", tmp_path / "vscode", tmp_path / "state.json")
    assert not (tmp_path / "home").exists()
    assert not (tmp_path / "vscode").exists()
    assert not (tmp_path / "state.json").exists()


def test_prompt_only_install_retains_hooks_settings_and_local_edits(tmp_path):
    home, projection = tmp_path / 'home', tmp_path / 'projection'
    state = tmp_path / 'state/installed.json'
    runtime = {home / '.claude/hooks/guard.sh': '#!/bin/sh\nexit 0\n',
               home / '.claude/settings.json': '{"unrelated":true}',
               home / '.codex/hooks.json': '{"hooks":{}}'}
    old_agent = home / '.claude/agents/obsolete.md'
    managed = {}
    for target, content in {**runtime, old_agent: 'old managed role'}.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode())
        managed[str(target)] = hashlib.sha256(content.encode()).hexdigest()
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({'managed': managed, 'hook_groups': {'Start': ['unchanged']}}))
    outputs = _server_outputs(catalog_fixture(), home, projection)
    stage(outputs, projection)
    install_prompt_projection(projection, home, home / 'vscode', state)
    assert not old_agent.exists()
    assert (home / '.codex/AGENTS.md').read_text() == outputs['AGENTS.md']
    for target, content in runtime.items():
        assert target.read_text() == content
    installed = json.loads(state.read_text())
    assert installed['hook_groups'] == {'Start': ['unchanged']}
    assert installed['source_kind'] == 'server-catalog'
    assert all(str(target) in installed['managed'] for target in runtime)
    (home / '.codex/AGENTS.md').write_text('operator edit')
    with pytest.raises(ValueError, match='changed locally'):
        install_prompt_projection(projection, home, home / 'vscode', state)
    assert (home / '.codex/AGENTS.md').read_text() == 'operator edit'


def test_rule_heads_are_explicit_scoped_and_revision_safe(tmp_path):
    catalog = catalog_fixture()
    old = next(value for value in catalog.snapshot.paradigms if value.key.slug == "rule")
    content = old.content.replace("projection: rule", "projection: rule\n  scope: special\n  paths: [src/**]").replace("Rule body.", "New rule.")
    new = old.model_copy(update={"revision": uuid4(), "content": content,
                                "digest": hashlib.sha256(content.encode()).hexdigest()})
    heads = tuple(reference for reference in catalog.snapshot.prompt_heads if reference.key != old.key) + (
        PromptExecutionRef(key=new.key, revision=new.revision, digest=new.digest, channel="stable"),)
    # Timestamp deliberately unchanged: heads, never list order or timestamps, select discovery.
    prompts = (*catalog.snapshot.paradigms, new)
    for values in (prompts, tuple(reversed(prompts))):
        snapshot = AgentCatalogSnapshot.create(catalog.snapshot.agents, values,
                                               catalog.snapshot.root_agent, heads)
        revised = catalog.model_copy(update={"snapshot": CatalogSnapshot.model_validate(snapshot.model_dump())})
        outputs = _server_outputs(revised, tmp_path, tmp_path / "cache")
        assert "rules/rule.md" not in outputs
        assert "New rule." in outputs["scopes/special/rules/rule.md"]
        assert "paths:\n- src/**" in outputs["scopes/special/rules/rule.md"]
        assert "special/rules" not in outputs["AGENTS.md"]
        assert outputs[f"references/paradigms/rule/{old.digest}/RULE.md"] == old.content
        assert outputs[f"references/paradigms/rule/{new.digest}/RULE.md"] == new.content


def test_custom_root_and_child_project_without_inventing_role_policy(tmp_path):
    catalog = catalog_fixture()
    agents = tuple(agent.model_copy(update={"role_key": None}) for agent in catalog.snapshot.agents)
    snapshot = AgentCatalogSnapshot.create(agents, catalog.snapshot.paradigms,
                                           catalog.snapshot.root_agent, catalog.snapshot.prompt_heads)
    revised = catalog.model_copy(update={"snapshot": CatalogSnapshot.model_validate(snapshot.model_dump())})
    outputs = _server_outputs(revised, tmp_path, tmp_path / "cache")
    org = json.loads(outputs["org.json"])
    assert org["coordinator"]["id"] == f"agent-{snapshot.root_agent.id}"
    assert len(org["agents"]) == 1
    assert "Main charter." in outputs["AGENTS.md"]
    assert "criteria" not in org["agents"][0]


@pytest.mark.parametrize("when", ["before_move", "after_move", "rollback", "rollback_move"])
def test_intervening_operator_write_is_never_overwritten(tmp_path, monkeypatch, when):
    home, projection = tmp_path / "home", tmp_path / "projection"
    state, vscode = tmp_path / "state/installed.json", tmp_path / "vscode"
    stage(_server_outputs(catalog_fixture(), home, projection), projection)
    install_prompt_projection(projection, home, vscode, state)
    previous_state = state.read_bytes()
    target = home / "AGENTS.md"
    original = target.read_bytes()
    outputs = _server_outputs(catalog_fixture(), home, projection)
    outputs["AGENTS.md"] = "updated projection\n"
    stage(outputs, projection)
    replace = os.replace
    injected = False

    def names(entry, folder: int | None, path: Path) -> bool:
        """Whether `entry` (inside descriptor `folder`, when given) is `path`: by name and folder identity."""
        if folder is None:
            return Path(entry) == path
        parent, opened = path.parent.stat(), os.fstat(folder)
        return entry == path.name and (opened.st_dev, opened.st_ino) == (parent.st_dev, parent.st_ino)

    def intervene(source, destination, **kwargs):
        nonlocal injected
        moves_target = names(source, kwargs.get("src_dir_fd"), target)
        publishes_state = names(destination, kwargs.get("dst_dir_fd"), state)
        if moves_target and when == "rollback_move" and injected:
            target.write_text("operator edit")
            return replace(source, destination, **kwargs)
        if moves_target and not injected and when in {"before_move", "after_move"}:
            injected = True
            if when == "before_move":
                target.write_text("operator edit")
            result = replace(source, destination, **kwargs)
            if when == "after_move":
                target.write_text("operator edit")
            return result
        if publishes_state and when in {"rollback", "rollback_move"}:
            injected = True
            if when == "rollback":
                target.write_text("operator edit")
            raise OSError("state publication failed")
        return replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", intervene)
    with pytest.raises((ValueError, OSError)):
        install_prompt_projection(projection, home, vscode, state)
    assert injected
    assert target.read_text() == "operator edit"
    assert state.read_bytes() == previous_state
    assert (home / ".codex/AGENTS.md").read_bytes() == original
    transaction = state.parent / ".prompt-install-transaction"
    if when == "before_move":
        assert not transaction.exists()
    else:
        assert any(path.read_bytes() == original for path in transaction.glob("backup-*"))
        assert (transaction / "recovery.json").is_file()
        with pytest.raises(ValueError, match="recovery"):
            install_prompt_projection(projection, home, vscode, state)


def test_install_copies_where_the_file_system_has_no_hard_links(tmp_path, monkeypatch, directory_backend):
    if directory_backend is not PathDirectory:
        pytest.skip("the POSIX backend publishes by hard link only")
    home, projection = tmp_path / "home", tmp_path / "projection"
    state, vscode = tmp_path / "state/installed.json", tmp_path / "vscode"

    def no_hard_links(*_args, **_kwargs):
        raise OSError(errno.EOPNOTSUPP, "this file system has no hard links")

    monkeypatch.setattr(os, "link", no_hard_links)
    for revision in ("first", "second"):
        outputs = _server_outputs(catalog_fixture(), home, projection)
        outputs["AGENTS.md"] = f"{revision} projection\n"
        stage(outputs, projection)
        install_prompt_projection(projection, home, vscode, state)
        assert [(home / name).read_text() for name in ("AGENTS.md", ".codex/AGENTS.md")] == [f"{revision} projection\n"] * 2
    assert not (state.parent / ".prompt-install-transaction").exists()


@pytest.mark.parametrize("race", [False, True])
def test_server_cache_compares_verified_content_on_every_hit(tmp_path, monkeypatch, race):
    catalog = catalog_fixture()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(AgentCatalog, "refresh", lambda *args, **kwargs: catalog)
    home = tmp_path / "home"
    destination = _server_destination(catalog, home, AgentToolList())

    def corrupt():
        outputs = _server_outputs(catalog, home, destination)
        outputs["AGENTS.md"] = "forged self-consistent cache"
        stage(outputs, destination)

    @contextmanager
    def guard(*args, **kwargs):
        if race:
            corrupt()
        yield catalog.access_generation

    monkeypatch.setattr(CatalogConnection, "access_guard", guard)
    if not race:
        corrupt()
    with pytest.raises(ValueError, match="differs from verified"):
        compile_server_prompt_projection(catalog.connection, home)


def test_a_galaius_granting_other_tools_compiles_the_same_catalog_beside_the_last_one(tmp_path, monkeypatch):
    """A galaius that lists other tools for the same catalog (an upgrade) compiles anew: the last
    one's files are never read as a forged cache."""
    catalog = catalog_fixture(worker_tools=['Read'])
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(AgentCatalog, "refresh", lambda *args, **kwargs: catalog)
    with monkeypatch.context() as earlier:  # the galaius before: no tool added to any list
        earlier.setattr(AgentToolList, "granted", lambda self, role, tools, prefix: list(tools))
        before = compile_server_prompt_projection(catalog.connection, tmp_path / "home")
    after = compile_server_prompt_projection(catalog.connection, tmp_path / "home")
    assert after != before and before.exists()


def test_server_cache_rejects_symlink_ancestor_before_writing(tmp_path, monkeypatch):
    catalog = catalog_fixture()
    outside = tmp_path / "outside"
    outside.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "galaius").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setattr(AgentCatalog, "refresh", lambda *args, **kwargs: catalog)
    with pytest.raises(ValueError, match="safe directory"):
        compile_server_prompt_projection(catalog.connection, tmp_path / "home")
    assert list(outside.iterdir()) == []


def test_install_consumes_current_rule_paths_and_holds_domain_outside_autoload(tmp_path):
    catalog = catalog_fixture()
    old = next(prompt for prompt in catalog.snapshot.paradigms if prompt.key.slug == "rule")
    content = old.content.replace("projection: rule", "projection: rule\n  paths: [src/**, tests/**]").replace("Rule body.", "Current rule.")
    new = old.model_copy(update={"revision": uuid4(), "content": content,
                                "digest": hashlib.sha256(content.encode()).hexdigest()})
    heads = tuple(ref for ref in catalog.snapshot.prompt_heads if ref.key != old.key) + (
        PromptExecutionRef(key=new.key, revision=new.revision, digest=new.digest, channel="stable"),)
    snapshot = AgentCatalogSnapshot.create(catalog.snapshot.agents, (*catalog.snapshot.paradigms, new),
                                           catalog.snapshot.root_agent, heads)
    catalog = catalog.model_copy(update={"snapshot": CatalogSnapshot.model_validate(snapshot.model_dump())})
    home, projection, vscode = tmp_path / "home", tmp_path / "projection", tmp_path / "vscode"
    outputs = _server_outputs(catalog, home, projection)
    stage(outputs, projection)
    install_prompt_projection(projection, home, vscode, tmp_path / "state.json")
    claude = (home / ".claude/rules/rule.md").read_text()
    code = (vscode / "rule.instructions.md").read_text()
    assert yaml.safe_load(claude.split("---")[1])["paths"] == ["src/**", "tests/**"]
    assert yaml.safe_load(code.split("---")[1])["applyTo"] == "src/**,tests/**"
    assert "Current rule." in claude and "Rule body." not in claude
    assert (projection / f"references/paradigms/rule/{old.digest}/RULE.md").read_text() == old.content
    assert (projection / f"references/paradigms/rule/{new.digest}/RULE.md").read_text() == new.content
    assert (home / ".claude/scopes/domain/agents/worker.md").is_file()
    assert (home / ".claude/scopes/domain/skills/skill/SKILL.md").is_file()
    assert not (home / ".claude/agents/worker.md").exists()
    assert not (home / ".codex/skills/skill").exists()
    assert not (vscode / "worker.agent.md").exists()
    assert not (vscode / "skill.skill.instructions.md").exists()


def test_missing_authoritative_heads_requires_server_upgrade(tmp_path):
    catalog = catalog_fixture()
    catalog = catalog.model_copy(update={"snapshot": catalog.snapshot.model_copy(update={"prompt_heads": ()})})
    with pytest.raises(ValueError, match="authoritative prompt heads; upgrade the server"):
        _server_outputs(catalog, tmp_path, tmp_path / "projection")


@pytest.mark.parametrize("denial", ["refresh", "generation"])
def test_denied_server_install_never_writes_consumer_state(tmp_path, monkeypatch, denial):
    catalog = catalog_fixture()
    monkeypatch.setattr(CatalogConnection, "path", classmethod(lambda cls: tmp_path / "connection.json"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    if denial == "refresh":
        def denied(*args, **kwargs):
            raise CatalogAuthenticationError("access denied")
        monkeypatch.setattr(AgentCatalog, "refresh", denied)
    else:
        monkeypatch.setattr(AgentCatalog, "refresh", lambda *args, **kwargs: catalog)
        compiled = compile_server_prompt_projection(catalog.connection, tmp_path / "home")
        with catalog.connection.access_guard():
            generation = catalog.connection.session_path().with_suffix(".generation")
            generation.write_text(str(uuid4()))
            generation.chmod(0o600)
        monkeypatch.setattr("galaius.prompts.projection.compile_server_prompt_projection", lambda *args: compiled)
    with pytest.raises(CatalogAuthenticationError):
        install_server_prompt_projection(catalog.connection, tmp_path / "home", tmp_path / "vscode", tmp_path / "state/installed.json")
    assert not (tmp_path / "home").exists()
    assert not (tmp_path / "vscode").exists()
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("unsafe", ["consumer_parent", "vscode_root", "recorded_target"])
def test_install_rejects_paths_outside_consumer_roots(tmp_path, unsafe):
    home, projection, vscode = tmp_path / "home", tmp_path / "projection", tmp_path / "vscode"
    state = tmp_path / "state.json"
    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "CLAUDE.md"
    protected.write_text("operator content")
    stage({"instructions.md": "new instructions", "vscode-instructions.md": "new instructions"}, projection)
    if unsafe == "consumer_parent":
        home.mkdir()
        (home / ".claude").symlink_to(outside, target_is_directory=True)
    elif unsafe == "vscode_root":
        vscode.symlink_to(outside, target_is_directory=True)
    else:
        state.write_text(json.dumps({"managed": {str(protected): hashlib.sha256(protected.read_bytes()).hexdigest()}}))
    with pytest.raises(ValueError, match="safe directory|escapes its root|adoption manifest"):
        install_prompt_projection(projection, home, vscode, state)
    assert protected.read_text() == "operator content"
    assert list(outside.iterdir()) == [protected]


def test_independent_connection_processes_lock_before_reading_shared_install_state(tmp_path):
    home, vscode, state = tmp_path / "home", tmp_path / "vscode", tmp_path / "state/installed.json"
    projections = [tmp_path / name for name in ("first", "second")]
    for index, projection in enumerate(projections):
        stage({"AGENTS.md": f"revision {index}"}, projection)
        manifest = json.loads((projection / MANIFEST_NAME).read_text())
        manifest["access_generation"] = "00000000-0000-0000-0000-000000000000"
        (projection / MANIFEST_NAME).write_text(json.dumps(manifest))
    script = """
import sys
from pathlib import Path
from uuid import UUID
from galaius.prompts import projection
from galaius.agents.catalog.connection import CatalogConnection
root, source, ordinal = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
CatalogConnection.path = classmethod(lambda cls: root / 'connection.json')
connection = CatalogConnection(endpoint=f'http://127.0.0.1:{8817 + ordinal}',
    auth_mode='preview', workspace_id=UUID(int=ordinal + 1))
projection.compile_server_prompt_projection = lambda *args: source
read_state = projection.InstalledState.load
def observed_read(cls, path):
    result = read_state(path)
    print('READ', flush=True)
    if ordinal == 0:
        sys.stdin.readline()
    return result
projection.InstalledState.load = classmethod(observed_read)
print('START', flush=True)
projection.install_server_prompt_projection(connection, root / 'home', root / 'vscode',
    root / 'state/installed.json')
print('DONE', flush=True)
"""
    processes, readers = [], []
    try:
        for index, projection in enumerate(projections):
            process = subprocess.Popen([sys.executable, "-c", script, str(tmp_path), str(projection), str(index)],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True)
            processes.append(process)
            # A reader thread, not select(): Windows cannot poll a pipe.
            lines: queue.Queue[str] = queue.Queue()
            reader = threading.Thread(target=lambda stream=process.stdout, into=lines: [
                into.put(line.strip()) for line in stream], daemon=True)
            reader.start()
            readers.append((reader, lines))
            assert lines.get(timeout=120) == "START", "installer did not start"
            if index == 0:
                assert lines.get(timeout=120) == "READ"
            else:
                with pytest.raises(queue.Empty):
                    lines.get(timeout=0.3)  # still waiting for the lock: it has not read the state
        processes[0].stdin.write("continue\n")
        processes[0].stdin.flush()
        for process, (reader, lines) in zip(processes, readers):
            process.wait(timeout=120)
            assert process.returncode == 0, process.stderr.read()
            reader.join(timeout=120)
            assert "DONE" in list(lines.queue)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
    assert (home / "AGENTS.md").read_text() == "revision 1"
    assert (home / ".codex/AGENTS.md").read_text() == "revision 1"
    managed = json.loads(state.read_text())["managed"]
    assert all(hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest for path, digest in managed.items())
    assert not (state.parent / ".prompt-install-transaction").exists()


def _worker_header(outputs):
    return yaml.safe_load(outputs['scopes/domain/agents/worker.md'].split('---\n')[1])


def test_projection_lists_only_tools_this_server_can_dispatch(tmp_path):
    """A listed tool is a callable tool: the projection resolves every `mcp__galaius__…` name
    against the registry `call_tool` reads, and refuses the install when one is missing (#224 —
    a role was told about tools its session could not dispatch, and read "No such tool
    available" mid-task)."""
    from galaius.server.core import dispatchable_tools

    dispatchable = sorted(dispatchable_tools())
    assert {'navigate', 'screenshot', 'session', *CONVERSATION_TOOLS} <= set(dispatchable)
    listed = ['Read', *(f'mcp__galaius__{name}' for name in dispatchable)]
    outputs = _server_outputs(catalog_fixture(worker_tools=listed), tmp_path / 'home', tmp_path / 'projection')
    assert _worker_header(outputs)['tools'] == listed

    with pytest.raises(ValueError, match=r"cannot dispatch: mcp__galaius__teleport"):
        _server_outputs(catalog_fixture(worker_tools=['Read', 'mcp__galaius__teleport']),
                        tmp_path / 'home', tmp_path / 'projection')


def test_projection_leaves_another_server_s_tools_alone(tmp_path):
    """Only galaius's own prefix is ours to judge — a foreign MCP tool is listed as written."""
    listed = ['Bash', 'mcp__other__navigate', 'mcp__galaius__navigate', *CONVERSATIONS, *EVERY_ROLE]  # Bash reads files: the conversation tools come with it
    outputs = _server_outputs(catalog_fixture(worker_tools=listed), tmp_path / 'home', tmp_path / 'projection')
    assert _worker_header(outputs)['tools'] == listed


@pytest.mark.parametrize(('worker_tools', 'expected'), [
    # The conversation tools for a role whose list reads files, then what the server connected it to: listed, so callable.
    (['Read'], ['Read', *CONVERSATIONS, *EVERY_ROLE, 'mcp__galaius__ext__Context7__query-docs']),
    (['Write'], ['Write', *EVERY_ROLE, 'mcp__galaius__ext__Context7__query-docs']),  # reads no file: no conversation tool, yet its report tool
    ([], []),                                                           # no list = every tool already: stays unrestricted
])
def test_projection_gives_a_role_the_external_tools_the_server_connects_it_to(tmp_path, worker_tools, expected):
    gateway = AgentToolList(revision='r1', agents={'worker': ('ext__Context7__query-docs',), 'other': ('ext__Notion__search',)},
                            tools=(GatewayTool(name='ext__Context7__query-docs', server_id=str(uuid4()), tool='query-docs'),
                                   GatewayTool(name='ext__Notion__search', server_id=str(uuid4()), tool='search')))
    outputs = _server_outputs(catalog_fixture(worker_tools=worker_tools), tmp_path / 'home', tmp_path / 'projection', gateway)
    assert _worker_header(outputs)['tools'] == expected


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("case,role,sent_by", [
    ("installed", "main", ()), ("other_role", "worker", ("claude", "codex")),
    ("stale_projection", "main", ("claude", "codex")), ("edited_file", "main", ("claude", "codex")),
    ("no_install", "main", ("claude", "codex")),
    # Codex reads AGENTS.override.md INSTEAD of AGENTS.md; Claude ignores it.
    ("codex_override", "main", ("codex",)),
])
def test_coordinator_body_is_sent_once(tmp_path, monkeypatch, provider, case, role, sent_by):
    """The coordinator's body reaches the model once: from the CLI's installed user instructions
    file when it holds this exact snapshot's composition, else in the role prompt as before."""
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    catalog = catalog_fixture()
    home, projection = tmp_path / 'home', tmp_path / 'projection'
    stage(_server_outputs(catalog, home, projection), projection)
    manifest = json.loads((projection / MANIFEST_NAME).read_text())
    manifest['catalog_cursor'] = 'older-snapshot' if case == 'stale_projection' else catalog.snapshot.cursor
    (projection / MANIFEST_NAME).write_text(json.dumps(manifest))
    if case != 'no_install':
        install_prompt_projection(projection, home, home / 'vscode', tmp_path / 'xdg/galaius/prompts/installed.json')
    cli = PROVIDERS[provider]
    environment = {'HOME': str(home)}
    instructions = home / {'claude': '.claude/CLAUDE.md', 'codex': '.codex/AGENTS.md'}[provider]
    if case == 'edited_file':
        instructions.write_text(instructions.read_text() + '\nlocal edit')
    if case == 'codex_override':
        (home / '.codex/AGENTS.override.md').write_text('operator override')
    sent = provider in sent_by
    prompt = _role_prompt(catalog, role, cli, environment)
    body = {'main': 'Main charter.', 'worker': 'Worker charter.'}[role]
    assert prompt.startswith(f'AGENT_ROLE: {role}\n')
    assert (body in prompt) is sent
    if not sent:
        assert body in instructions.read_text() and str(instructions) in prompt


@pytest.mark.parametrize('case,role,expected', [
    # Which of the three files holding the rules (`sub` = the login folder's, `claude` / `agents` = the ones under home) are NOT loaded.
    ('default_login', 'main', {'agents'}),                       # the CLI's user file IS `claude`: loaded once
    ('subscription', 'main', {'claude', 'agents'}),             # the folder's file loads, home's ancestor copies do not
    ('subscription', 'worker', {'sub', 'claude', 'agents'}),    # its role prompt carries its own body: none of main's rules
    ('default_login', 'worker', {'claude', 'agents'}),
    ('subscription', None, {'sub', 'claude', 'agents'}),        # a community agent
    ('stale_snapshot', 'main', {'sub', 'claude', 'agents'}),    # the file is not this snapshot's: the role prompt carries the body
    ('own_text', 'worker', {'claude', 'agents'}),               # his own text in the login folder is never excluded
])
def test_rules_reach_a_run_once(tmp_path, monkeypatch, case, role, expected):
    """The coordinator's rules sit in the login folder's user file AND in copies under home that every project there loads as an
    ancestor's: a run loads one copy (the coordinator) or none (any other role)."""
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    catalog = catalog_fixture()
    home, projection = tmp_path / 'home', tmp_path / 'projection'
    sub = home / '.galaius/subscriptions/login'
    stage(_server_outputs(catalog, home, projection), projection)
    manifest = json.loads((projection / MANIFEST_NAME).read_text())
    manifest['catalog_cursor'] = catalog.snapshot.cursor
    (projection / MANIFEST_NAME).write_text(json.dumps(manifest))
    install_prompt_projection(projection, home, home / 'vscode', tmp_path / 'xdg/galaius/prompts/installed.json')
    sub.mkdir(parents=True)
    (sub / 'CLAUDE.md').write_text('a stale copy of the rules, written by an earlier adoption')
    install_prompt_projection(projection, home, home / 'vscode', sub / PROJECTION_STATE, consumers=ConsumerHomes.folder(home, '.claude', sub))
    paths = {'sub': sub / 'CLAUDE.md', 'claude': home / '.claude/CLAUDE.md', 'agents': home / 'AGENTS.md'}
    assert paths['sub'].read_bytes() == paths['claude'].read_bytes()  # the install took the adopted copy over
    if case == 'stale_snapshot':
        state = sub / PROJECTION_STATE
        state.write_text(state.read_text().replace(catalog.snapshot.cursor, 'older-snapshot'))
        (tmp_path / 'xdg/galaius/prompts/installed.json').write_text(
            (tmp_path / 'xdg/galaius/prompts/installed.json').read_text().replace(catalog.snapshot.cursor, 'older-snapshot'))
    if case == 'own_text':
        paths['sub'].write_text('his own rules')
    user = paths['claude'] if case == 'default_login' else paths['sub']
    unloaded = set(unloaded_rules(catalog, role, user, home))
    assert unloaded == {paths[name] for name in expected}


def test_a_login_folder_s_instructions_are_the_installs_not_a_copy_of_the_default_logins(tmp_path):
    """`Subscription.adopt` leaves a file the install manages alone: a copy of the default login's, older, would be a local edit to it."""
    from galaius.agents.limits.subscriptions import Subscription
    subscription = Subscription.create(uuid4(), 'claude')
    default = tmp_path / '.claude'
    default.mkdir()
    (default / 'CLAUDE.md').write_text('the default login\'s, older')
    environment = {'HOME': str(tmp_path), 'CLAUDE_CONFIG_DIR': str(default)}
    subscription.adopt(environment)
    assert (subscription.folder / 'CLAUDE.md').read_text() == 'the default login\'s, older'  # not yet installed: the copy stands
    (subscription.folder / 'CLAUDE.md').write_text('the install\'s')
    (subscription.folder / Subscription.PROMPT_STATE).write_text(json.dumps({'managed': {str(subscription.folder / 'CLAUDE.md'): 'x'}}))
    subscription.adopt(environment)
    assert (subscription.folder / 'CLAUDE.md').read_text() == 'the install\'s'


def test_a_turn_names_the_rules_files_the_cli_must_not_load():
    """`claudeMdExcludes` in the turn's `--settings` (absolute paths, so no pattern of his own is widened); none listed, none sent."""
    from galaius.agents.providers import ClaudeTurnSettings
    sent = lambda **kw: json.loads(ClaudeTurnSettings(bash_output_chars=1, name='x-1', **kw).arguments()[3])
    assert sent(unloaded=('/h/.claude/CLAUDE.md', '/h/AGENTS.md'))['claudeMdExcludes'] == ['/h/.claude/CLAUDE.md', '/h/AGENTS.md']
    assert 'claudeMdExcludes' not in sent()
