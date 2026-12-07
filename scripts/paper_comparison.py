#!/usr/bin/env python3
"""Capture and evaluate prospective conservative-probability paper tests."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from analysis.paper_comparison import capture_comparison, evaluate_comparisons, worker
from config.paths import PROJECT_ROOT, DB_PATH


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('status','report','pending','capture','_worker'))
    parser.add_argument('--reviewed',type=Path)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--store',type=Path)
    parser.add_argument('--quote-evidence',type=Path)
    parser.add_argument('--costs',type=Path,help='Optional JSON with basis estimated/provided and explicit cash costs by report decision_id')
    args=parser.parse_args()
    if args.mode=='_worker':
        if not args.reviewed or not args.output: parser.error('_worker requires reviewed and output')
        worker(args.reviewed,args.output)
        return
    if args.output:
        target=args.output.resolve()
        roots=[(PROJECT_ROOT/'output').resolve(),(DB_PATH.parent/'paper_comparison').resolve()]
        if target.suffix!='.json' or (PROJECT_ROOT.resolve() in target.parents and not any(r in target.parents for r in roots)):
            parser.error('Reports must be JSON outside protected project inputs; use output/ or the paper store')
    if args.mode=='capture':
        if not args.reviewed: parser.error('capture requires --reviewed')
        from scripts.rebuild_card import draft_card
        expected=json.loads(args.reviewed.read_text(encoding='utf-8'))
        draft,_,_=draft_card(league=expected.get('league'))
        if draft!=expected: parser.error('Reviewed inputs changed; create a new reviewed preview')
        run=capture_comparison(draft,store=args.store,quote_evidence=args.quote_evidence)
        result={'capture':str(run) if run else None,
                'status':'FROZEN_NOT_PUBLISHED' if run else 'NO_NEW_SELECTIONS',
                'note':'Only normal reviewed publication confirms this experiment.'}
    else:
        result=evaluate_comparisons(store=args.store,costs=args.costs)
        if args.mode=='pending':
            result={'status':result['status'],'errors':result['errors'],
                    'fixtures':result['pending_fixtures']}
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    main()
