"""Audit Gemini task files without publishing. Recover only genuine per-row results."""
import argparse
import json
from pathlib import Path

from gemini_sheet import FIELDS, SOURCE, check_quality, signature, verify_pack, require, restore
from apply_chatgpt_review import validate


def ranges(seq):
    runs=[]
    for n in sorted(seq):
        if runs and n==runs[-1][1]+1:
            runs[-1][1]=n
        else:
            runs.append([n,n])
    return ','.join(str(lo) if lo==hi else f'{lo}-{hi}' for lo,hi in runs)


def audit(pack, checkpoints):
    original=verify_pack(pack)
    expected=dict(schema_version=3,batch_id=pack['batch_id'],sheet=signature(pack),candidate_count=len(original))
    rows={}
    for doc in checkpoints:
        require(isinstance(doc,dict) and all(doc.get(k)==v for k,v in expected.items()),'checkpoint identity mismatch')
        require(isinstance(doc.get('rows'),list) and doc['rows'],'empty/missing rows')
        seen=set()
        for row in doc['rows']:
            require(isinstance(row,list) and len(row)==10,'checkpoint row shape')
            n=row[0]
            require(type(n) is int and 1<=n<=len(original) and n not in seen,'invalid/duplicate row index')
            seen.add(n)
            require(n not in rows or json.dumps(rows[n])==json.dumps(row),'conflicting checkpoints for row '+str(n))
            rows[n]=row
    errors={}
    for n,row in rows.items():
        item={**{k:original[n-1][k] for k in SOURCE},**dict(zip(FIELDS,row[1:]))}
        try:
            require(item['decision'] in ('keep','reject'),'invalid decision')
            check_quality([item],pack['generated_beijing'])
        except SystemExit as exc:
            errors[str(n)]=str(exc)
    missing=set(range(1,len(original)+1))-rows.keys()
    report={**expected,'received':len(rows),'missing_count':len(missing),'missing':ranges(missing),
            'invalid_count':len(errors),'invalid':errors,'status':'incomplete'}
    merged=None
    if not missing and not errors:
        result={**expected,'rows':[rows[n] for n in sorted(rows)]}
        full=restore(result,pack)
        validate(full)
        check_quality(full['items'],pack['generated_beijing'],pack)
        require(any(x['decision']=='keep' for x in full['items']),'no accepted items')
        merged=result
        report['status']='complete_pending_editorial_audit'
    return report,merged


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('input_pack',type=Path)
    parser.add_argument('files',nargs='+',type=Path)
    parser.add_argument('--directory',type=Path,required=True,help='A new private staging directory')
    args=parser.parse_args()
    def read(p):
        return json.loads(p.read_text(encoding='utf-8-sig'))
    report,merged=audit(read(args.input_pack),[read(p) for p in args.files])
    args.directory.mkdir(parents=True,exist_ok=False)
    (args.directory/'audit.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print('CHECKPOINT',report['status'],'received',report['received'],'invalid',report['invalid_count'],
          'missing',report['missing_count'],'ranges',report['missing'][:160])
    if merged is None:
        raise SystemExit(2)
    (args.directory/'gemini_response.json').write_text(json.dumps(merged,ensure_ascii=False,separators=(',',':')),encoding='utf-8')


if __name__=='__main__':
    main()
