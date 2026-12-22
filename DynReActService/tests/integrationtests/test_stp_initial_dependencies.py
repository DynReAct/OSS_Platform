"""Cold-start regression: the browser must know STP callbacks before visiting STP."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


class InitialStpDependenciesTest(unittest.TestCase):
    def test_oss_first_dependencies_and_fin01_orders(self):
        code = r'''
import os
from pathlib import Path
from dynreact.app_config import ConfigProvider
root = Path(os.environ['STP_TEST_ROOT'])
c = ConfigProvider.config
c.profile = None
c.auth_method = None
c.aggregation = False
c.stp_frontend = 'default'
c.config_provider = 'default+file:' + str(root / 'DynReActService/data/site.json')
c.snapshot_provider = 'default+file:' + str(root / 'DynReActService/data/snapshots')
Path('stp.json').write_text((root / 'DynReActService/data/stp_context.json').read_text())
c.short_term_planning = 'default+file:stp.json'
os.environ['SHORT_TERM_PLANNING_PARAMS'] = c.short_term_planning
from dynreact.gui.dash_app import app
client = app.server.test_client()
# This must be the first HTTP request: no prior page layout can register STP.
r = client.get('/_dash-dependencies')
assert r.status_code == 200
loader = [d for d in r.json if 'equipment-raw-data' in d['output']
          and any(i['id'] == 'active-equipment-tab' for i in d['inputs'])]
assert loader, 'STP absent from initial dependencies'
import dash
for path in ['/stp', '/ltp', '/lots/create2']:
    assert any(p['path'] == path for p in dash.page_registry.values()), path
    assert client.get(path).status_code == 200, path
store = {'type': 'equipment-raw-data', 'equipment': 'FIN01'}
grid = {'type': 'equipment-ag-grid', 'equipment': 'FIN01'}
last = {'type': 'last-order-dd', 'equipment': 'FIN01'}
r = client.post('/_dash-update-component', json=dict(
    output=loader[0]['output'],
    outputs=[[dict(id=store, property='data')],
             [dict(id=grid, property='columnDefs')], [dict(id=last, property='options')]],
    inputs=[dict(id='active-equipment-tab', property='data', value='FIN01'),
            dict(id='ag-matypes', property='value', value='Orders'),
            dict(id='selected-snapshot', property='data', value=None),
            dict(id='lang', property='data', value='es')],
    state=[[dict(id=store, property='id', value=store)], [dict(id=store, property='data', value=None)]],
    changedPropIds=['active-equipment-tab.data']))
assert r.status_code == 200, r.data
rows = next(v['data'] for v in r.json['response'].values() if 'data' in v)
assert {row['id'] for row in rows} == {'order3', 'order6'}, rows
columns = next(v['columnDefs'] for v in r.json['response'].values() if 'columnDefs' in v)
assert columns[0]['headerName'] == 'Orden', columns[0]
'''
        env = os.environ.copy()
        env['STP_TEST_ROOT'] = str(ROOT)
        env['PYTHONPATH'] = os.pathsep.join(str(ROOT / p) for p in (
            'DynReActService', 'DynReActBase', 'SampleUseCase', 'ShortTermPlanning',
            'MidTermPlanning', 'LongTermPlanning'))
        with tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run([sys.executable, '-c', code], cwd=cwd, env=env,
                                    text=True, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
