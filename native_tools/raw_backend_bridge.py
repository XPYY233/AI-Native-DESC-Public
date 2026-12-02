"""Read the two packaged reference cases with the pinned upstream DESC parser."""
import hashlib
import importlib.abc
import json
from pathlib import Path
import sys

from native_tools import raw_reference_import as raw

PYTHON = Path(sys.executable)
SOURCE = raw.REFERENCE
PARSER = SOURCE / 'desc/input_reader.py'
SOURCE_FILES = {
    'desc/input_reader.py': 'b7c8c9baa905e76b1e5cd66570dd2d311d1ff38fa2cc231f1ad43ef607acfcb2',
    'desc/__init__.py': '54b3029855ca8e9976da516f4bcd0a11d25bf803115f2d58a9993823d15639ff',
    'desc/_version.py': '616aba89f1e99a2afcd50b53e90ecee4b71a35259e1ae9ad9c80450e8140bc51',
}
BOOTSTRAP = ('import sys; sys.path.insert(0,sys.argv[1]); '
             'from native_tools.raw_backend_bridge import main; main()')
ENV = {'PATH': '/usr/bin:/bin', 'DESC_BACKEND': 'numpy',
       'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1',
       'MKL_NUM_THREADS': '1', 'NUMEXPR_NUM_THREADS': '1',
       'VECLIB_MAXIMUM_THREADS': '1'}


def argv(case_id):
    if not isinstance(case_id, str) or case_id not in raw.EXPECTED:
        raise raw.ImportFault('INPUT_PATH_NOT_AUTHORIZED')
    return [str(PYTHON), '-I', '-B', '-c', BOOTSTRAP,
            str(Path(__file__).resolve().parents[1]), case_id]


class ParserOnly(importlib.abc.MetaPathFinder):
    """Keep numerical DESC modules and JAX outside the reader process."""

    def find_spec(self, fullname, path=None, target=None):
        if (fullname.split('.')[0] in {'jax', 'jaxlib'} or
                (fullname.startswith('desc.') and fullname not in
                 {'desc._version', 'desc.input_reader'})):
            raise raw.ImportFault('NON_PARSER_IMPORT_BLOCKED')
        return None


def parse(case_id):
    argv(case_id)
    for filename, digest in SOURCE_FILES.items():
        if hashlib.sha256((SOURCE / filename).read_bytes()).hexdigest() != digest:
            raise raw.ImportFault('NATIVE_PARSER_SOURCE_MISMATCH')
    sys.path.insert(0, str(SOURCE))
    guard = ParserOnly()
    sys.meta_path.insert(0, guard)
    try:
        import desc
        from desc._version import get_versions
        import desc.input_reader as parser
        version = get_versions()
        if (Path(desc.__file__).resolve() != SOURCE / 'desc/__init__.py' or
                Path(parser.__file__).resolve() != PARSER or
                desc.__version__ != '0.17.4' or version['full-revisionid'] != raw.UPSTREAM):
            raise raw.ImportFault('NATIVE_RUNTIME_MISMATCH')
        report = raw.import_file(raw.ROOT / case_id, expected_parser=PARSER)
        loaded = sorted(name for name in sys.modules
                        if name == 'desc' or name.startswith(('desc.', 'jax', 'jaxlib')))
        if set(loaded) - {'desc', 'desc._version', 'desc.input_reader'}:
            raise raw.ImportFault('NON_PARSER_IMPORT_BLOCKED')
        report['backend_runtime'] = {
            'version': desc.__version__, 'parser_file': 'desc/input_reader.py',
            'source_commit': raw.UPSTREAM, 'loaded_modules': loaded,
            'distribution': 'pinned upstream parser subset bundled with AI-Native DESC'}
        return report
    finally:
        sys.meta_path.remove(guard)
        sys.path.remove(str(SOURCE))


def main():
    if len(sys.argv) != 3:
        raise raw.ImportFault('INVALID_BRIDGE_ARGUMENTS')
    print(json.dumps(parse(sys.argv[2]), allow_nan=False))
