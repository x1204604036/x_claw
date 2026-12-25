import asyncio
import tempfile
from pathlib import Path
from x_claw.agent.acceptance import verify, validate_contract


async def check_acceptance():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        contract = {'files': {'result.json': {'json_schema': {'type': 'object', 'required': ['count'], 'properties': {'count': {'const': 3}}}}}}
        assert not verify(contract, 'done', root)['passed']
        (root/'result.json').write_text('{"count":2}', encoding='utf-8')
        assert not verify(contract, 'done', root)['passed']
        (root/'result.json').write_text('{"count":3}', encoding='utf-8')
        assert verify(contract, 'done', root)['passed']
        assert not verify({}, 'done', root, finish_reason='length')['passed']
        assert not verify({}, '', root)['passed']
        (root/'windows.txt').write_bytes(b'line\r\n')
        assert verify({'files':{'windows.txt':{'equals':'line\n'}}}, 'done', root)['passed']
        assert not verify({'response_schema': {'type': 'object'}}, '{"a":1,"a":2}', root)['passed']
        try:
            validate_contract({'response_schema': {'$ref':'http://127.0.0.1/private'}})
        except ValueError:
            pass
        else:
            raise AssertionError('external schema references admitted')
        assert not verify({'response_schema': {'$ref':'#/$defs/missing'}}, '{}', root)['passed']
        for name in ('../escape', 'C:/escape', 'private\\a'):
            try:
                validate_contract({'files': {name: {'exists': True}}})
            except ValueError:
                pass
            else:
                raise AssertionError('unsafe acceptance path')
        print('acceptance checks: ok')


if __name__ == '__main__':
    asyncio.run(check_acceptance())
