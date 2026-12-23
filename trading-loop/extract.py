#!/usr/bin/env python3
"""Extract per-ticker swing panel summary from UZI .cache + output dir."""
import json, sys
from pathlib import Path

CACHE = Path('/home/hatch/workspace/uzi-skill/skills/deep-analysis/scripts/.cache')
OUT = Path('/home/hatch/workspace/uzi-swing-top10')

def load(p):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except Exception as e:
        return {'_err': str(e)}

def main(code):
    c = CACHE / f'{code}'
    if not c.exists():
        for suf in ('.SZ', '.SH', '.BJ'):
            if (CACHE / f'{code}{suf}').exists():
                c = CACHE / f'{code}{suf}'
                break
    panel = load(c / 'panel.json')
    synth = load(c / 'synthesis.json')
    review = load(c / '_review_issues.json')
    gaps = synth.get('data_gaps', {}) if isinstance(synth, dict) else {}
    invs = panel.get('investors', []) if isinstance(panel, dict) else []
    active = [i for i in invs if i.get('signal') != 'skip']
    buy = [i['investor_id'] for i in active if i.get('signal') == 'bullish']
    bear = [i['investor_id'] for i in active if i.get('signal') == 'bearish']
    price = None
    bz = synth.get('buy_zones', {}) if isinstance(synth, dict) else {}
    if bz.get('youzi'):
        price = bz['youzi'].get('price')
    # swing position
    sys.path.insert(0, '/home/hatch/workspace/uzi-skill/skills/deep-analysis/scripts')
    overall = synth.get('overall_score') if isinstance(synth, dict) else None
    pos = None
    if overall is not None and price:
        try:
            from lib.a_share_swing import position_for_score
            pos = position_for_score(overall, equity=10000, price=price)
        except Exception as e:
            pos = {'_err': str(e)}
    meta = load(OUT / code / 'report.meta.json')
    print(f"=== {code} ===")
    print(f"overall={overall} verdict={synth.get('verdict_label')} fund={synth.get('fundamental_score')} consensus_synth={synth.get('panel_consensus')} consensus_panel={panel.get('panel_consensus')}")
    print(f"voters active={len(active)}/22 skip={22-len(active)} bullish={len(buy)} bearish={len(bear)}")
    print(f"  bullish: {buy}")
    print(f"  bearish: {bear}")
    print(f"coverage={gaps.get('coverage_pct')}% gaps={gaps.get('total_gaps')} review_passed={review.get('passed')} critical={review.get('critical_count')} warnings={review.get('warning_count')}")
    print(f"price(youzi)={price}")
    print(f"buy_zones={json.dumps(bz, ensure_ascii=False)}")
    bp = synth.get('dashboard', {}).get('battle_plan') if isinstance(synth, dict) else None
    print(f"battle_plan={json.dumps(bp, ensure_ascii=False)}")
    print(f"exit_triggers={json.dumps(synth.get('friendly', {}).get('exit_triggers'), ensure_ascii=False)}")
    print(f"swing_position={json.dumps(pos, ensure_ascii=False)}")
    print(f"one_liner={meta.get('one_liner') if isinstance(meta, dict) else meta}")
    print(f"active voters: {[(i['investor_id'], i.get('signal'), i.get('score')) for i in active]}")

if __name__ == '__main__':
    main(sys.argv[1])
