"""Offline archive and monthly detector history integration tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.test_trace_triage_archive import CODEX_STUB

REPO = Path(__file__).resolve().parents[1]
CLI = REPO / 'bin/trace-triage'


def trace(path: Path, sid: str, month: str, project: str = '/projects/demo', repeats: int = 4):
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = f'{month}-10T10:00:00Z'
    rows = [{'type': 'user', 'sessionId': sid, 'cwd': project, 'timestamp': ts,
             'message': {'role': 'user', 'content': 'check the result'}}]
    for n in range(repeats):
        rows.append({'type': 'assistant', 'sessionId': sid, 'cwd': project, 'timestamp': ts,
                     'message': {'id': f'm{n}', 'role': 'assistant', 'content': [
                         {'type': 'tool_use', 'id': f't{n}', 'name': 'Bash', 'input': {'command': 'false'}}]}})
        rows.append({'type': 'user', 'sessionId': sid, 'cwd': project, 'timestamp': ts,
                     'message': {'role': 'user', 'content': [
                         {'type': 'tool_result', 'tool_use_id': f't{n}', 'is_error': True,
                          'content': 'Error: command failed'}]}})
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


def world(tmp_path):
    wiki, roots, state = tmp_path / 'wiki', tmp_path / 'roots', tmp_path / 'state.json'
    a, b = roots / 'live', roots / 'copy'
    sid1 = 'aaaaaaaa-0000-0000-0000-000000000000'
    sid2 = 'bbbbbbbb-0000-0000-0000-000000000000'
    trace(a / f'{sid1}.jsonl', sid1, '2026-02')
    trace(b / f'{sid1}.jsonl', sid1, '2026-02')
    trace(b / f'{sid2}.jsonl', sid2, '2026-03')
    trace(b / 'private' / 'cccccccc-0000-0000-0000-000000000000.jsonl',
          'cccccccc-0000-0000-0000-000000000000', '2026-02', '/projects/private-project')
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    engine = bindir / 'codex'
    engine.write_text(CODEX_STUB.replace("printf '## Clusters\\nstub\\n'", "printf '## Clusters\\nstub\\n\\n## AUTO-APPLY-SAFE\\n### Check calls (slug: check-calls)\\nmeta: confidence=high; sessions=3; scope=universal; paths=-; rule=Check calls.\\nSessions: aaaaaaaa, bbbbbbbb, dddddddd\\n\\n## NEEDS-OWNER\\n- none\\n\\n## NOISE\\n'"))
    engine.chmod(0o755)
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PATH': f'{bindir}:{os.environ["PATH"]}',
           'TRACE_TRIAGE_WIKI': str(wiki), 'TRACE_ARCHIVE_CLAUDE_ROOTS': f'{a},{b}',
           'TRACE_ARCHIVE_CODEX_ROOT': str(roots / 'codex'), 'TRACE_ARCHIVE_STATE': str(state),
           'TRACE_ANALYTICS_PYTHON': sys.executable}
    return wiki, state, env


def run(env, *args):
    return subprocess.run([str(CLI), *args], env=env, text=True, capture_output=True)


def test_month_split_dedup_private_resume_and_no_promotion(tmp_path):
    wiki, state, env = world(tmp_path)
    dry = run(env, 'archive-mine', '--from', '2026-02', '--to', '2026-03', '--dry-run')
    assert dry.returncode == 0, dry.stderr
    assert '2026-02 sessions=1 candidates=1' in dry.stdout
    assert '2026-03 sessions=1 candidates=1' in dry.stdout
    assert not state.exists()
    done = run(env, 'archive-mine', '--from', '2026-02', '--to', '2026-03')
    assert done.returncode == 0, done.stderr
    archive = wiki / 'claude-auto/trace-triage/archive'
    assert len(list((archive / '2026-02/candidates').glob('*.md'))) == 1
    assert len(list((archive / '2026-03/candidates').glob('*.md'))) == 1
    assert (archive / 'triage-2026-02.md').exists()
    assert (archive / 'triage-2026-03.md').exists()
    assert json.loads(state.read_text())['finished'] == ['2026-02', '2026-03']
    row = json.loads((wiki / 'lessons/rules/ledger.json').read_text())['check-calls']
    assert row['cited'] == 2 and not row['promoted'] and row['state'] == 'pending'
    assert row['pending_reason'] == 'needs scenario'
    assert set(row['sources']) == {'archive-2026-02', 'archive-2026-03'}
    assert 'check-calls' in (archive / 'summary.md').read_text()
    again = run(env, 'archive-mine', '--from', '2026-02', '--to', '2026-03')
    assert '2026-02 skipped' in again.stdout and '2026-03 skipped' in again.stdout


def test_byte_cap_prefers_most_flagged_and_reports_drop(tmp_path):
    wiki, state, env = world(tmp_path)
    root = Path(env['TRACE_ARCHIVE_CLAUDE_ROOTS'].split(',')[0])
    sid = 'dddddddd-0000-0000-0000-000000000000'
    trace(root / f'{sid}.jsonl', sid, '2026-02', repeats=15)
    for digit in 'ef0123':
        extra = digit * 8 + '-0000-0000-0000-000000000000'
        trace(root / f'{extra}.jsonl', extra, '2026-02')
    env['TRACE_TRIAGE_MAX_CHARS'] = '6500'
    result = run(env, 'archive-mine', '--from', '2026-02', '--to', '2026-02')
    assert result.returncode == 0, result.stderr
    text = (wiki / 'claude-auto/trace-triage/archive/triage-2026-02.md').read_text()
    assert 'dropped' in text.lower()
    assert 'dddddddd' in text


def test_history_shape_and_private_exclusion(tmp_path):
    wiki, _, env = world(tmp_path)
    rules = wiki / 'lessons/rules'
    rules.mkdir(parents=True)
    (rules / 'ledger.json').write_text(json.dumps({'pgrep-wait-loop-self-match': {
        'title': 'Repeat shell command', 'precision': 0.8, 'promoted_date': '2026-03-05',
        'state': 'promoted'}}))
    result = run(env, 'effect', '--history', '--from', '2026-02')
    assert result.returncode == 0, result.stderr
    body = (wiki / 'lessons/rules/history.md').read_text()
    assert '| Detector | Precision | Promotion | 2026-02 | 2026-03 |' in body
    assert '| Main sessions | | | 1 | 1 |' in body
    assert '2026-03' in body and '0.8' in body


def test_codex_signature_uses_canonical_tool_name(tmp_path):
    from lib.trace_analytics import detectors
    path = tmp_path / 'rollout-2026-02-10T10-00-00-01a0aaaa-0000-7000-8000-000000000000.jsonl'
    rows = [
        {'type': 'session_meta', 'timestamp': '2026-02-10T10:00:00Z', 'payload':
         {'id': '01a0aaaa-0000-7000-8000-000000000000', 'cwd': '/projects/demo'}},
        {'type': 'response_item', 'timestamp': '2026-02-10T10:00:01Z', 'payload':
         {'type': 'function_call', 'name': 'exec_command', 'call_id': 'x',
          'arguments': json.dumps({'cmd': 'pgrep -f worker; echo worker'})}},
    ]
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    session = detectors.parse_codex_trace(path)
    assert detectors.DETECTORS['pgrep-wait-loop-self-match'].fn(session)


def test_codex_signature_reads_a_compressed_rollout_and_skips_non_object_lines(tmp_path):
    import zstandard
    from lib.trace_analytics import detectors
    path = tmp_path / 'rollout-2026-02-10T10-00-00-01a0aaaa-0000-7000-8000-000000000001.jsonl.zst'
    rows = [
        {'type': 'session_meta', 'timestamp': '2026-02-10T10:00:00Z', 'payload':
         {'id': '01a0aaaa-0000-7000-8000-000000000001', 'cwd': '/projects/demo'}},
        {'type': 'response_item', 'timestamp': '2026-02-10T10:00:01Z', 'payload':
         {'type': 'function_call', 'name': 'exec_command', 'call_id': 'x',
          'arguments': json.dumps({'cmd': 'pgrep -f worker; echo worker'})}},
    ]
    text = '7\n' + ''.join(json.dumps(row) + '\n' for row in rows)
    path.write_bytes(zstandard.ZstdCompressor().compress(text.encode()))
    session = detectors.parse_codex_trace(path)
    assert session.session_id == '01a0aaaa-0000-7000-8000-000000000001'
    assert detectors.DETECTORS['pgrep-wait-loop-self-match'].fn(session)


def test_one_failed_month_does_not_stop_next_month(tmp_path):
    wiki, state, env = world(tmp_path)
    bindir = Path(env['PATH'].split(':')[0])
    engine = bindir / 'codex'
    engine.write_text(engine.read_text().replace('cat > /dev/null',
        'cat > /dev/null\n[[ "$TRACE_TRIAGE_DATE_TAG" == "2026-02" ]] && exit 1'))
    claude = bindir / 'claude'
    claude.write_text('#!/usr/bin/env bash\nexit 1\n')
    claude.chmod(0o755)
    result = run(env, 'archive-mine', '--from', '2026-02', '--to', '2026-03')
    assert result.returncode == 1
    assert '2026-02 FAILED' in result.stderr
    assert (wiki / 'claude-auto/trace-triage/archive/triage-2026-03.md').exists()
    assert json.loads(state.read_text())['finished'] == ['2026-03']
