"""Separate v010 candidate stdio server; not the readonly t02c server."""
import argparse
import asyncio
import json
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
from task_service import v010
from task_service.service import Fault


def obj(properties, required=None):
    return {'type': 'object', 'properties': properties,
            'required': list(properties) if required is None else required,
            'additionalProperties': False}


ID = {'type': 'string', 'pattern': '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'}
PLAN = obj({**{k: {'type': 'integer', 'minimum': 0} for k in
               ('L', 'M', 'N', 'L_grid', 'M_grid', 'N_grid')},
            **{k: {'type': 'integer', 'minimum': 1} for k in ('maxiter', 'cpu_threads')},
            **{k: {'type': 'number', 'exclusiveMinimum': 0} for k in
               ('ftol', 'xtol', 'gtol', 'wall_seconds')},
            'optimizer': {'const': 'lsq-exact'}})
SCHEMAS = {
    'import_task': obj({'case_id': {'enum': ['DSHAPE', 'HELIOTRON']}}),
    'inspect_task': obj({'task_id': ID}),
    'prepare_desc_plan': obj({'task_id': ID, 'plan': PLAN}),
    'submit_solve': obj({'request': obj({'task_id': ID, 'gate_id': ID, 'request_id': ID}), 'plan': PLAN}),
    'inspect_run': obj({'run_id': ID, 'after_seq': {'type': 'integer', 'minimum': 0},
                        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 1000}}, ['run_id']),
    'read_results': obj({'run_id': ID, 'quantity': {'enum': ['artifacts', 'logs', 'observations', 'resources']}}),
    'verify_run': obj({'run_id': ID, 'action': {'enum': ['status', 'report']}}, ['run_id']),
    'run_package': {'type': 'object', 'oneOf': [
        obj({'action': {'const': 'export'}, 'run_id': ID, 'workspace_id': ID}),
        obj({'action': {'const': 'verify'}, 'workspace_id': ID})]},
}
NATIVE_INPUT = obj({'source_json': {'type': 'string', 'minLength': 1, 'maxLength': 131072},
                    'source_sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
                    'units': {'const': 'SI'}, 'closure': {'const': 'fixed_iota'}, 'plan': PLAN})
OUTPUT = {'type': 'object', 'oneOf': [
    obj({'ok': {'const': True}, 'schema_version': {'const': v010.SCHEMA_VERSION},
         'operation': {'type': 'string'}, 'data': {'type': 'object'}}),
    obj({'ok': {'const': False}, 'schema_version': {'const': v010.SCHEMA_VERSION},
         'operation': {'type': 'string'}, 'error': obj(
             {'code': {'type': 'string'}, 'type': {'type': 'string'},
              'details': {'type': 'array', 'items': {'type': 'string'}}}, ['code', 'type'])})]}


class Candidate:
    def __init__(self, service, workspace, frozen_gate=None):
        self.frozen_gate = frozen_gate
        self.schemas = dict(SCHEMAS)
        if frozen_gate is not None:
            self.schemas["register_native_input"] = NATIVE_INPUT
        self.service = service
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir():
            raise Fault('INVALID_WORKSPACE')

    def call(self, operation, arguments):
        try:
            if operation not in self.schemas:
                raise Fault('UNSUPPORTED_OPERATION')
            Draft202012Validator(self.schemas[operation]).validate(arguments)
            arguments = dict(arguments)
            self.service._policy()
            if operation == 'register_native_input':
                from task_service.native_input import register
                result = v010.response(operation, data=register(self.service, self.frozen_gate, **arguments))
            elif operation == 'import_task':
                from task_service.raw_registry import import_task
                result = v010.response(operation, data=import_task(self.service, **arguments))
            else:
                if operation == 'run_package':
                    # Client selects one new directory name, never an absolute path.
                    target = self.workspace / arguments['workspace_id']
                    if target.is_symlink() or target.resolve().parent != self.workspace:
                        raise Fault('PATH_NOT_AUTHORIZED')
                    if arguments['action'] == 'export':
                        self.service._policy('write')
                        if target.exists():
                            raise Fault('DESTINATION_EXISTS')
                    elif not target.is_dir():
                        raise Fault('PACKAGE_NOT_FOUND')
                    arguments['workspace_id'] = str(target)
                result = v010.call(operation, self.service, **arguments)
        except ValidationError:
            result = v010.response(operation, error={'code': 'INVALID_ARGUMENT', 'type': 'ValidationError'})
        except (ValueError, OSError) as exc:
            result = v010.response(operation, error={'code': str(exc), 'type': type(exc).__name__})
        Draft202012Validator(OUTPUT).validate(result)
        return result


def main():
    parser = argparse.ArgumentParser()
    for flag in ('database', 'policy', 'backend-policy', 'workspace'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--native-protocol-id', help='Enable native input using this frozen operator protocol')
    parser.add_argument('--native-protocol-file', type=Path, help='Published UTF-8 protocol to preview')
    args = parser.parse_args()
    if bool(args.native_protocol_id) != bool(args.native_protocol_file):
        parser.error('specify both native protocol options')
    from desc_execution.service import DescService
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import Tool, ToolAnnotations, CallToolResult, TextContent
    service = DescService(args.database, args.policy, args.backend_policy)
    candidate = Candidate(service, args.workspace)
    if args.native_protocol_file is not None:
        from task_service.native_input import configure_gate
        with args.native_protocol_file.open('rb') as stream:
            frozen = configure_gate(service, args.native_protocol_id, stream.read(262145))
        candidate = Candidate(service, args.workspace, frozen)
    app = Server('ai-native-desc', version='0.1.0')

    @app.list_tools()
    async def list_tools():
        return [Tool(name=name, description=('Register exact user-provided UTF-8 desc-native-product/v1 JSON. Supply its SHA-256, '
                                  'SI units, fixed iota and an explicit plan. Returns the frozen gate and '
                                  'a preview. No approval or solver execution.' if name == 'register_native_input'
                                  else 'v010 candidate: ' + name + '; no scientific acceptance'),
                     inputSchema=schema, outputSchema=OUTPUT,
                     annotations=ToolAnnotations(readOnlyHint=name in
                         ('inspect_task', 'inspect_run', 'read_results', 'verify_run'),
                         destructiveHint=False, openWorldHint=False))
                for name, schema in candidate.schemas.items()]

    @app.call_tool()
    async def call_tool(name, arguments):
        result = candidate.call(name, arguments)
        return CallToolResult(content=[TextContent(type='text', text=json.dumps(result))],
                              structuredContent=result, isError=not result['ok'])

    async def serve():
        async with stdio_server() as (reader, writer):
            await app.run(reader, writer, app.create_initialization_options())
    asyncio.run(serve())


if __name__ == '__main__':
    main()
