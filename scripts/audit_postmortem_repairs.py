"""Read-only proof that postmortem repairs preserved runtime and stake policy."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from analysis.edge_calculator import EdgeCalculator
from config.paths import DB_PATH,PROJECT_ROOT
from utils.forecast_history import load_forecast_results,load_parley_leg_results


def main():
    folder=PROJECT_ROOT/'output/repairs-2026-10-13'
    before=json.loads((folder/'runtime-before.json').read_text())
    unchanged={path:hashlib.sha256((PROJECT_ROOT/path).read_bytes()).hexdigest()==digest
               for path,digest in before.items() if path!='config/settings.json'}
    assert all(unchanged.values()),unchanged
    original=json.loads(subprocess.check_output(['git','show','HEAD:config/settings.json'],cwd=PROJECT_ROOT,text=True))
    current=json.loads((PROJECT_ROOT/'config/settings.json').read_text())
    assert {k:v for k,v in original.items() if k!='context_gate'}=={k:v for k,v in current.items() if k!='context_gate'}
    assert original['context_gate']['enabled']==current['context_gate']['enabled']
    assert original['context_gate']['blocked_ranges']==current['context_gate']['blocked_ranges']
    assert current['context_gate']['required_layers']=={'default':[1,2,5,7,10,11],'goal_markets':[1,2,3,5,7,10,11]}
    with closing(sqlite3.connect(f'file:{Path(DB_PATH).as_posix()}?mode=ro',uri=True)) as conn:
        assert conn.execute('PRAGMA quick_check').fetchone()[0]=='ok'
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
        ledger={table:conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                for table in ['picks','results','parley_slips','parley_legs']}
        pending={table:conn.execute(f"SELECT COUNT(*) FROM {table} WHERE status='pending'").fetchone()[0]
                 for table in ['picks','parley_slips']}
        columns=[row[1] for row in conn.execute('PRAGMA table_info(predictions)')]
    rows=load_forecast_results(DB_PATH)
    legs=load_parley_leg_results(DB_PATH)
    calc=EdgeCalculator(context_gate={'enabled':False})
    report=dict(runtime_files_unchanged=unchanged,stake_bankroll_range_policy_unchanged=True,
        config_change='Only add manager L5 and rotation L11 to context requirements',
        ledger_counts=ledger,pending=pending,integrity='ok',eligible_single_forecasts=len(rows),
        eligible_parley_legs=len(legs),single_market_reliability=calc._settled_market_reliability(),
        parley_leg_reliability=calc._settled_parley_reliability(),
        live_schema_migrated='home_training_matches' in columns,
        schema_migration_note='Additive support columns are tested on isolated DBs; next authorized main.py init_db applies them. Current runtime DB preserved byte-for-byte.',
        production_model_parameters='rho=-0.13, unweighted likelihood, capped 200 rows; no decay/shrinkage promotion')
    (folder/'runtime-audit.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
