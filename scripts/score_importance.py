#!/usr/bin/env python3
"""Deterministic fallback score for Radar-News; country and political identity are not score factors."""
import json
import re
import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "daily.json"

# The fallback approximates the same five editorial dimensions used by AI:
# reader information value (30), impact (25), novelty/progress (20),
# sustained significance (15), and timeliness (10). It is a fallback, not an AI score.
SEVERE = {
    'war': 22, '战争': 22, 'invasion': 21, '入侵': 21, 'nuclear strike': 24, '核打击': 24,
    'missile attack': 17, '导弹袭击': 17, 'airstrike': 16, '空袭': 16, 'terrorist attack': 18,
    '恐怖袭击': 18, 'mass casualty': 18, '大规模伤亡': 18, 'earthquake': 15, '地震': 15,
    'pandemic': 17, '大流行': 17, 'outbreak': 13, '疫情暴发': 13, 'blackout': 12, '大停电': 12,
    'ceasefire': 10, '停火': 10, 'sanctions': 10, '制裁': 10, 'financial crisis': 18, '金融危机': 18,
    'emergency': 8, '紧急状态': 8, 'casualties': 8, '伤亡': 8, 'evacuation': 8, '撤离': 8,
}
IMPACT = {
    'policy': 8, '政策': 8, 'regulation': 8, '监管': 8, 'law': 7, '法律': 7,
    'interest rate': 10, '利率': 10, 'central bank': 9, '央行': 9, 'tariff': 9, '关税': 9,
    'trade deal': 8, '贸易协议': 8, 'election result': 8, '选举结果': 8, 'resigns': 6, '辞职': 6,
    'approved': 5, '批准': 5, 'launches': 4, '发布': 4, 'signed': 5, '签署': 5,
    'funding': 4, '融资': 4, 'acquisition': 6, '收购': 6, 'merger': 6, '合并': 6,
    'clinical trial': 6, '临床试验': 6, 'deployment': 5, '部署': 5, 'production': 4, '生产': 4,
}
NOVELTY = {
    'breakthrough': 9, '突破': 9, 'first ever': 8, '首次': 8, 'record': 6, '纪录': 6,
    'new model': 6, '新模型': 6, 'new application': 7, '新应用': 7, 'open source': 5, '开源': 5,
    'demonstrates': 5, '展示': 5, 'achieves': 5, '实现': 5, 'discovers': 6, '发现': 6,
    'researchers found': 5, '研究发现': 5, 'new benchmark': 6, '新基准': 6,
}
SUSTAINED = {
    'global': 6, '全球': 6, 'national': 4, '全国': 4, 'industry': 5, '行业': 5,
    'market share': 6, '市场份额': 6, 'supply chain': 6, '供应链': 6, 'infrastructure': 5, '基础设施': 5,
    'long-term': 4, '长期': 4, 'strategic': 5, '战略': 5, 'competition': 5, '竞争': 5,
}
# AI/LLM coverage explicitly values new applications, capability frontiers, and competition.
AI_APPLICATIONS = [
    'application', 'use case', 'deployed', 'deployment', 'workflow', 'agent', 'agents',
    'healthcare', 'medical', 'education', 'finance', 'coding', 'software engineering',
    'robotics', 'manufacturing', 'customer service', 'scientific discovery', 'drug discovery',
    '新应用', '应用场景', '落地', '部署', '工作流', '智能体', '医疗', '教育', '金融',
    '编程', '软件开发', '机器人', '制造业', '客服', '科学发现', '药物研发'
]
AI_FRONTIER = [
    'reasoning', 'coding benchmark', 'multimodal', 'context window', 'long context',
    'state-of-the-art', 'sota', 'benchmark', 'frontier model', 'capability', 'performance',
    'inference speed', 'training efficiency', 'model size', 'new model', 'open weights',
    '推理能力', '编程能力', '多模态', '上下文长度', '最先进', '基准测试', '前沿模型',
    '能力提升', '性能', '推理速度', '训练效率', '新模型', '开放权重'
]
AI_COMPETITION = [
    'competition', 'race', 'rival', 'rivals', 'competes', 'market share', 'pricing war',
    'launches against', 'challenger', 'funding round', 'investment', 'partnership',
    'acquisition', 'ipo', 'benchmark lead', '领先', '竞争', '竞赛', '对手', '市场份额',
    '价格战', '融资', '投资', '合作', '收购', '上市', '超越', '挑战者'
]
ACTION_WORDS = [
    'announces', 'announced', 'launches', 'launched', 'releases', 'released', 'approved',
    'approves', 'signed', 'signs', 'bans', 'banned', 'resigns', 'resigned', 'wins',
    'achieves', 'demonstrates', 'announced', '宣布', '发布', '推出', '批准', '签署',
    '禁止', '辞职', '赢得', '实现', '展示', '突破', '启动', '生效'
]

def normalize(e):
    return ((str(e.get('title') or '') + ' ' + str(e.get('title_zh') or '') + ' ' +
             str(e.get('summary') or e.get('description') or '')).lower())

def matched_terms(t, terms):
    found = []
    for term in terms:
        k = term.lower()
        if re.search(r'[a-z]', k):
            if re.search(r'(?<![a-z0-9])' + re.escape(k) + r'(?![a-z0-9])', t):
                found.append(term)
        elif k in t:
            found.append(term)
    return found

def parse_time(value):
    try:
        return dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None

def freshness(e):
    published = parse_time(e.get('published_at'))
    if not published:
        return 0
    if published.tzinfo is None:
        published = published.replace(tzinfo=dt.timezone.utc)
    hours = max(0, (dt.datetime.now(dt.timezone.utc) - published.astimezone(dt.timezone.utc)).total_seconds() / 3600)
    return 10 if hours <= 4 else 8 if hours <= 12 else 6 if hours <= 24 else 3 if hours <= 72 else 1

def score(e):
    t = normalize(e)
    category = str(e.get('category') or '')
    # Each dimension is capped independently. The country, political party, office-holder name,
    # and source count never directly add/subtract importance points.
    reader_value = min(30, 15 + min(8, len(matched_terms(t, IMPACT)) * 2) +
                       min(7, len(matched_terms(t, ACTION_WORDS)) * 2))
    impact = min(25, 5 + max([v for k, v in SEVERE.items() if k.lower() in t] or [0]) +
                 min(12, sum(v for k, v in IMPACT.items() if k.lower() in t)))
    novelty = min(20, 4 + sum(v for k, v in NOVELTY.items() if k.lower() in t))
    sustained = min(15, 4 + sum(v for k, v in SUSTAINED.items() if k.lower() in t))
    ai_related = category.lower() in ('ai/llm', 'ai', 'large language models', '大模型') or any(
        term in t for term in ('large language model', 'llm', 'artificial intelligence', 'generative ai',
                               '大语言模型', '大模型', '生成式人工智能'))
    ai_signals = 0
    if ai_related:
        app_hits = matched_terms(t, AI_APPLICATIONS)
        frontier_hits = matched_terms(t, AI_FRONTIER)
        competition_hits = matched_terms(t, AI_COMPETITION)
        # These are signals of substantive progress, not bonuses for the AI label alone.
        ai_signals = min(12, len(app_hits) * 3) + min(12, len(frontier_hits) * 3) + min(10, len(competition_hits) * 3)
        novelty = min(20, novelty + min(8, len(frontier_hits) * 2 + len(app_hits) * 2))
        sustained = min(15, sustained + min(5, len(competition_hits) * 2))
    total = min(100, reader_value + impact + novelty + sustained + freshness(e))
    # Do not add source-count or publisher prestige points to importance; these belong to credibility.
    # Do not apply academic-paper penalties, country-tier weights, or named-politician overrides.
    total = max(0, min(100, int(round(total))))
    level = ('全球重大' if total >= 90 else '国家重大' if total >= 80 else
             '重要事件' if total >= 70 else '值得关注' if total >= 60 else '一般动态')
    e['importance'] = total
    e['importance_level'] = level
    e['importance_model'] = 'V25 fallback: reader value, impact, novelty, sustained significance, timeliness; country-neutral'
    e['importance_breakdown'] = {
        'reader_information_value': reader_value,
        'impact': impact,
        'novelty_progress': novelty,
        'sustained_significance': sustained,
        'timeliness': freshness(e),
    }
    if ai_related:
        e['ai_news_signals'] = {
            'new_applications': len(matched_terms(t, AI_APPLICATIONS)),
            'capability_frontier': len(matched_terms(t, AI_FRONTIER)),
            'competition': len(matched_terms(t, AI_COMPETITION)),
        }
    return e

def main():
    data = json.loads(DAILY.read_text(encoding='utf-8'))
    for tier in data.get('tiers', {}).values():
        for country in tier.values():
            country['events'] = [score(event) for event in country.get('events', [])]
            country['events'].sort(key=lambda event: (int(event.get('importance', 0)), event.get('published_at') or ''), reverse=True)
            country['count'] = len(country['events'])
    data['ai_news'] = [score(event) for event in data.get('ai_news', [])]
    data['ai_news'].sort(key=lambda event: (int(event.get('importance', 0)), event.get('published_at') or ''), reverse=True)
    data['ai_news_count'] = len(data['ai_news'])
    data['ai_news_status'] = 'ready' if len(data['ai_news']) == 20 else 'partial'
    data['importance_model'] = {
        'version': 'V25',
        'principle': 'Reader information value first; no country, political identity, or academic-type score bias.',
        'dimensions': {
            'reader_information_value': 30,
            'impact': 25,
            'novelty_progress': 20,
            'sustained_significance': 15,
            'timeliness': 10,
        },
        'credibility': 'Separate from importance; source quality is not an importance bonus.',
        'ai_llm_focus': ['new applications', 'capability frontiers', 'competition'],
    }
    data['version'] = 'V25.0'
    DAILY.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')

if __name__ == '__main__':
    main()
