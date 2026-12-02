"""Fixed public raw inputs registered as explicitly non-executable candidates."""
import json
import os
from pathlib import Path
import subprocess

from native_tools import raw_reference_import as raw
from native_tools.raw_backend_bridge import ENV, PYTHON, SOURCE, argv
from .service import Fault, digest



def parse_fixed(case_id):
    if case_id not in raw.EXPECTED:
        raise Fault('INPUT_PATH_NOT_AUTHORIZED')
    path, _, sha = raw.read_authorized(raw.ROOT / case_id)
    if not PYTHON.is_file() or not (SOURCE / 'desc/input_reader.py').is_file():
        raise Fault('UNAVAILABLE')
    try:
        result = subprocess.run(
            argv(case_id), cwd=SOURCE, env=ENV,
            capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise Fault('UNAVAILABLE')
        report = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise Fault('UNAVAILABLE') from exc
    if report.get('input_file_sha256') != sha:
        raise Fault('RAW_INTEGRITY')
    return report


def native_candidate(project):
    """Rename only: retain signed real-product indices and native iota values."""
    return {'format': 'desc-native-product/v1', 'Psi': project['Psi_Wb'],
            'NFP': project['NFP'], 'sym': project['sym'],
            'R': project['boundary_R_m_n_c'], 'Z': project['boundary_Z_m_n_c'],
            'pressure': _profile(project['pressure_rho_power']),
            'iota': _profile(project['iota_rho_power'])}


def _profile(rows):
    result = []
    for power, coefficient in rows:
        if isinstance(power, bool) or int(power) != power or power < 0:
            raise Fault('INVALID_PROFILE_POWER')
        result.append([int(power), coefficient])
    return result


def import_task(service, case_id):
    service._policy('write')
    if not isinstance(case_id, str) or case_id not in raw.EXPECTED:
        raise Fault('INPUT_PATH_NOT_AUTHORIZED')
    report = parse_fixed(case_id)
    if (report.get('case') != case_id or report.get('input_file_sha256') != raw.EXPECTED[case_id]
            or report.get('upstream_commit') != raw.UPSTREAM
            or report.get('equilibrium_instantiated') is not False
            or report.get('solve_called') is not False or report.get('all_fields_match') is not True):
        raise Fault('RAW_INTEGRITY')
    spec = {'format': 'desc-raw-import-only/v1', 'source_kind': 'physical-input',
            'raw_sha256': report['input_file_sha256'], 'case_id': case_id,
            'native_candidate': native_candidate(report['project']),
            'compatibility': {'executable': False, 'status': 'import-only',
                              'reason': 'symbol mapping not independently approved',
                              'conversion': 'field rename only; native real-product modes and iota unchanged'},
            'raw_import': report}
    body = {'source_kind': 'physical-input', 'spec': spec}
    task_id = 'raw-' + digest(body)
    stored = service.put(task_id, 'physics', body)
    return {'task_id': task_id, 'source_kind': 'physical-input',
            'physics_sha256': stored['sha256'], 'source_ref': case_id,
            'raw_sha256': spec['raw_sha256'], 'missing': [],
            'capability': 'import-only', 'executable': False,
            'compatibility': spec['compatibility']}
