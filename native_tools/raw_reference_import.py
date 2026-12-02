"""Restricted raw-reference import. No Equilibrium or solve; shared native parser."""
import argparse, hashlib, io, json, math, os, stat
from pathlib import Path
UPSTREAM="3c39221323e16fb19c9f843067c3a170628ad517"
REFERENCE = Path(__file__).resolve().parent / "reference"
ROOT = REFERENCE / "tests/inputs"
EXPECTED={"DSHAPE":"9debab289215fe57eb09d8edf8c9c1db73b29f3a3c1d6d652b5cc69e8e5c46ca","HELIOTRON":"c78efb66ce87c6c7d4a98555417a3306935a5d824bf857a351b329709a164872"}
class ImportFault(ValueError): pass

def read_authorized(path):
    p=Path(path).absolute()
    if p.is_symlink():raise ImportFault("INPUT_SYMLINK_NOT_AUTHORIZED")
    if p.parent!=ROOT or p.name not in EXPECTED:raise ImportFault("INPUT_PATH_NOT_AUTHORIZED")
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):raise ImportFault("INPUT_NOT_REGULAR")
        raw=f.read(131073)
    if len(raw)>131072:raise ImportFault("INPUT_TOO_LARGE")
    sha=hashlib.sha256(raw).hexdigest()
    if sha!=EXPECTED[p.name]:raise ImportFault("INPUT_NOT_FROZEN_REFERENCE")
    return p,raw,sha

def native_parse(raw, *, expected_parser=None):
    try:
        from desc import __version__
        import desc.input_reader as module
        if __version__ != "0.17.4":raise ImportFault("NATIVE_VERSION_MISMATCH")
        if expected_parser is None:
            expected_parser=REFERENCE / "desc/input_reader.py"
        if hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()!=hashlib.sha256(expected_parser.read_bytes()).hexdigest():raise ImportFault("NATIVE_PARSER_SOURCE_MISMATCH")
        from desc.input_reader import InputReader
        return InputReader().parse_inputs(io.StringIO(raw.decode("utf-8")))
    except ImportFault:raise
    except Exception as e:raise ImportFault("NATIVE_PARSE_UNAVAILABLE_OR_INVALID: "+type(e).__name__) from e

def rows(value):
    result=value.tolist() if hasattr(value,"tolist") else value
    json.dumps(result,allow_nan=False)
    return result

def adapt(step):
    if step.get("current") is not None:raise ImportFault("CLOSURE_NOT_SUPPORTED")
    if step.get("iota") is None:raise ImportFault("IOTA_MISSING")
    surface=rows(step["surface"])
    return {"units":"SI","coordinate_convention":"native DESC real-product modes; negative m/n denote sine(abs(mode)*angle); no angle or iota reversal", "NFP":int(step["NFP"]),"sym":bool(step["sym"]),"Psi_Wb":float(step["Psi"]),"closure":"fixed_iota", "boundary_R_m_n_c":[[int(m),int(n),float(rc)] for l,m,n,rc,zc in surface],"boundary_Z_m_n_c":[[int(m),int(n),float(zc)] for l,m,n,rc,zc in surface],"pressure_rho_power":rows(step["pressure"]),"iota_rho_power":rows(step["iota"])}

def digest_parser():
    import desc.input_reader as module
    return hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()

def import_file(path, *, expected_parser=None):
    p,raw,sha=read_authorized(path)
    steps = native_parse(raw) if expected_parser is None else native_parse(raw, expected_parser=expected_parser)
    if not steps:raise ImportFault("NO_CONTINUATION_STEPS")
    s=steps[-1];project=adapt(s)
    native={"NFP":int(s["NFP"]),"sym":bool(s["sym"]),"Psi_Wb":float(s["Psi"]),"closure":"fixed_iota" if s.get("iota") is not None and s.get("current") is None else "unsupported", "boundary_R_m_n_c":[[int(x[1]),int(x[2]),float(x[3])] for x in s["surface"]],"boundary_Z_m_n_c":[[int(x[1]),int(x[2]),float(x[4])] for x in s["surface"]],"pressure_rho_power":rows(s["pressure"]),"iota_rho_power":rows(s["iota"])}
    fields=[{"field":k,"native":v,"project":project[k],"matches":v==project[k]} for k,v in native.items()]
    return {"schema":"b02-raw-file-import/v1","raw_file_import":True,"case":p.name,"origin":f"https://github.com/PlasmaControl/DESC/blob/{UPSTREAM}/tests/inputs/{p.name}","input_file_sha256":sha,"upstream_commit":UPSTREAM,"entrypoint":"python -m native_tools.raw_reference_import","native_parser":"desc.input_reader.InputReader.parse_inputs; in-memory exact file bytes","parser_code_sha256":digest_parser(),"parser_independence":"shared native parser; adapter serialization comparison, NOT independent parser validation","selected_step":len(steps)-1,"continuation_step_count":len(steps),"pressure_steps":[rows(x["pressure"]) for x in steps],"project":project,"comparison":fields,"all_fields_match":all(x["matches"] for x in fields),"iota_policy":"preserve native values; no automatic sign flip; historical project D-shape convention remains pending owner", "equilibrium_instantiated":False,"solve_called":False,"scientific_acceptance":"NOT ISSUED; not full B02 acceptance"}

def main():
    a=argparse.ArgumentParser();a.add_argument("input");a.add_argument("output");args=a.parse_args()
    path, _, _ = read_authorized(args.input)
    from .raw_backend_bridge import parse
    result = parse(path.name)
    with Path(args.output).open("x") as f:json.dump(result,f,indent=2,allow_nan=False);f.write("\n")
if __name__=="__main__":main()
