"""Rule-identifiability diagnostics for Inspector, with no dataset/model access.

Only explicit policy clarifications belong in this input, never evaluation rows.
The backend recomputes the result at confirmation.  Only the confirmed rule_text
is a policy for downstream use; questions and raw answers are not prompt examples.
"""
from collections import Counter
from itertools import product
import re
import unicodedata


# Version the actual decision semantics, not just the outer JSON layout.
_VERSION = 1
_MANUAL = {
    'classification': (
        ('priority', '同时命中多个类别时，按什么顺序判断？',
         '同一输入可能兼属多个类别，需要可执行的优先级或多选规则。'),
        ('unknown', '没有合适类别或证据不足时，应该输出什么？',
         '明确拒答、转人工或兜底类别，避免把猜测当作确定结果。'),
    ),
    'structured': (
        ('missing', '输入中缺少字段或值不确定时，如何表示？',
         '例如缺键、null、空字符串和拒绝输出，在结构评分中不等价。'),
        ('conflict', '字段值冲突时如何选取？单位和精度如何处理？',
         '需要可复现的来源优先级与换算边界，避免隐式编造。'),
    ),
    'content_quality': (
        ('usable', '什么样的结果可以直接使用？请写出可核对的标准。',
         '可核对标准能区分真正的内容提升与单纯风格偏好。'),
        ('veto', '哪些严重错误即使总分高也必须退回？',
         '把不可妥协的事实或约束与一般质量评分分开。'),
    ),
}
_UNDECIDED = {'', '?', '...', '-', '待定', '未定', '不确定', '不知道', '暂不清楚',
              '待确认', '待补充', '暂无', 'todo', 'tbd', 'unknown'}
_PASS, _CHECK, _REJECT = '通过', '补测', '退回'
_OUTCOMES = (_PASS, _CHECK, _REJECT)
_CASE_FIELDS = ('qualified', 'failed', 'unknown', 'severe')


def _fields(value, allowed, field):
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise ValueError(f'{field}必须是仅含受支持字段的对象，不得传入数据集或自评状态')


def _text(value, field, limit=1000, *, empty=False):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f'{field}须为不超过{limit}字的文字')
    if any(unicodedata.category(c) in ('Cs', 'Cc', 'Cf') and c not in '\n\r\t'
           for c in value):
        raise ValueError(f'{field}不得含不可见控制字符')
    value = value.strip()
    if not empty and not _answered(value):
        raise ValueError(f'请明确填写{field}')
    return value


def _answered(text):
    return unicodedata.normalize('NFKC', text).casefold() not in _UNDECIDED


def _result(family, status, summary, *, questions=None, count=None, left=None,
            rule_text='', **extra):
    return {'version': _VERSION, 'family': family, 'status': status,
            'questions': questions or [], 'summary': summary, 'rule_text': rule_text,
            'candidate_count': count, 'remaining_count': left, **extra}


def _manual(spec):
    _fields(spec, ('family', 'task_type', 'answers'), '人工规则澄清')
    task = spec.get('task_type')
    if not isinstance(task, str) or task not in _MANUAL:
        raise ValueError('请选择分类、结构化提取或内容质量任务')
    prompts = _MANUAL[task]
    raw = spec.get('answers', {})
    _fields(raw, (key for key, _, _ in prompts), '澄清回答')
    questions, policy = [], []
    for key, prompt, why in prompts:
        value = _text(raw.get(key, ''), '澄清回答', empty=True)
        answered = _answered(value)
        questions.append({'id': key, 'prompt': prompt, 'why': why,
                          'required': True, 'options': [], 'answered': answered})
        if answered:
            policy.append(f'{prompt}\n{value}')
    missing = len(prompts) - len(policy)
    if missing:
        return _result('manual', 'ambiguous', f'还有 {missing} 个业务边界待明确。',
                       questions=questions)
    return _result('manual', 'resolved', '已填写必要规则，须人工核对后确认；不代表已穷尽所有业务例外。',
                   questions=questions, rule_text='\n'.join(policy))


def _score(sizes):
    """Smallest worst surviving class; prefer a balanced split on ties."""
    return max(sizes), sum(x*x for x in sizes)


def _why(counts):
    worst = max(counts.values())
    return (f'在已声明的候选内，不同规则给出不同结论。回答后最多剩 {worst} 套，'
            f'至少排除 {sum(counts.values()) - worst} 套；数量不是概率。')


def _question(key, prompt, counts, **extra):
    return {'id': key, 'prompt': prompt, 'why': _why(counts), 'required': True,
            'options': list(counts), 'counts': dict(counts), **extra}


def _limits(value, low, high, field):
    if (not isinstance(value, list) or len(value) != 2 or
            any(type(v) is not int for v in value) or
            not low <= value[0] <= value[1] <= high):
        raise ValueError(f'{field}须是{low}到{high}以内的整数闭区间 [最小值, 最大值]')
    return range(value[0], value[1] + 1)


def _rate_answer(row):
    _fields(row, (*_CASE_FIELDS, 'decision'), '边界回答')
    q, f, u, severe = (row.get(k) for k in _CASE_FIELDS)
    if (any(type(v) is not int or not 0 <= v <= 10**9 for v in (q, f, u))
            or q+f+u == 0 or type(severe) is not int or severe not in (0, 1)
            or row.get('decision') not in _OUTCOMES):
        raise ValueError('请提供非空批次的三项非负整数（各不超过10亿）、0或1严重标记，以及通过/补测/退回的结论')
    return q, f, u, severe, row['decision']


def _decision(q, f, u, severe, minimum, percent):
    if severe:
        return _REJECT
    n = q + f + u
    if n < minimum:
        return _CHECK
    if 100*q >= n*percent:
        return _PASS
    if 100*(q+u) < n*percent:
        return _REJECT
    return _CHECK


def _rate_question(pairs):
    """Exact minimax over all non-severe integer batches with total 1..100.

    For each total, a cumulative histogram counts eligible hypotheses by
    threshold. This avoids evaluating every batch against every hypothesis.
    Counts for pass and reject follow from the two integer bounds; all others
    require another test. These probes separate any two supported pairs:
    total=min(m1,m2) all good distinguishes different minimums, and total=100
    with qualified=min(t1,t2) and zero unknowns distinguishes thresholds.
    """
    by_min = [[] for _ in range(101)]
    for minimum, threshold in pairs:
        by_min[minimum].append(threshold)
    hist = [0]*101
    best, data = None, None
    total = len(pairs)
    for n in range(1, 101):
        for threshold in by_min[n]:
            hist[threshold] += 1
        eligible = sum(hist)
        if not eligible:
            continue
        prefix = [0]*101
        prefix[0] = hist[0]
        for i in range(1, 101):
            prefix[i] = prefix[i-1] + hist[i]
        # A whole interval of qualified counts often selects the same rules.
        # Only its endpoints matter: maximize q and minimize unknowns for a
        # given pair of cumulative counts, without changing the answer split.
        first, last = {}, {}
        for i in range(n+1):
            size = prefix[100*i//n]
            first.setdefault(size, i)
            last[size] = i
        for passed, q in last.items():
            for covered, start in first.items():
                if covered < passed:
                    continue
                upper = max(q, start)
                rejected = eligible - covered
                retest = total - passed - rejected
                sizes = (passed, retest, rejected)
                # Last tie-breakers favor small cases and fewer uncertain items.
                score = (*_score(sizes), n, upper-q, -q)
                if best is None or score < best:
                    best = score
                    data = (q, n-upper, upper-q, sizes)
        # Lower bound for any split into at most three groups.
        k, r = divmod(total, 3)
        if best[1] == (3-r)*k*k + r*(k+1)*(k+1):
            break
    q, f, u, sizes = data
    counts = {label: size for label, size in zip(_OUTCOMES, sizes) if size}
    case = dict(zip(_CASE_FIELDS, (q, f, u, 0)))
    question = _question(f'batch-{q}-{f}-{u}-0',
                         f'合格 {q} 项，不合格 {f} 项，未知 {u} 项，无严重错误。应如何判定？',
                         counts, case=case)
    reasons = []
    if any(m > q+f+u for m, _ in pairs):
        reasons.append('最小样本量')
    if len([size for size in sizes if size]) > 1 and (
            (_PASS in counts and _REJECT in counts) or u):
        reasons.append('合格率与未知项边界' if u else '合格率门槛')
    question['why'] = f"这组假设数据用于区分{'、'.join(reasons)}。" + question['why']
    return question


def _rate_gate(spec):
    _fields(spec, ('family', 'min_samples', 'percent', 'answers'), '批次阈值规则')
    mins = _limits(spec.get('min_samples', [1, 20]), 1, 100, '最小样本数')
    thresholds = _limits(spec.get('percent', [70, 100]), 0, 100, '合格率百分比')
    rows = spec.get('answers', [])
    if not isinstance(rows, list) or len(rows) > 64:
        raise ValueError('边界回答须为不超过64条的数组')
    answers = [_rate_answer(row) for row in rows]
    pairs = list(product(mins, thresholds))
    count = len(pairs)
    for index, (q, f, u, severe, expected) in enumerate(answers, 1):
        pairs = [(m, t) for m, t in pairs
                 if _decision(q, f, u, severe, m, t) == expected]
        if not pairs:
            return _result('rate_gate', 'conflict',
                           f'第 {index} 条回答与此前约束或当前规则族不相容，请核对规则范围和回答。',
                           count=count, left=0, conflict_at=index)
    if len(pairs) > 1:
        return _result('rate_gate', 'ambiguous',
                       f'已声明的 {count} 套批次规则中仍有 {len(pairs)} 套符合回答，不能唯一判断。',
                       questions=[_rate_question(pairs)], count=count, left=len(pairs))
    m, t = pairs[0]
    rule = (f'总数=合格数+不合格数+未知数，严重标记不计入总数。有严重错误先退回；'
            f'否则总数不足 {m} 时补测；其余按 {t}% 合格率判定：'
            f'合格数×100≥总数×{t} 时通过，(合格数+未知数)×100<总数×{t} 时退回，其他补测。')
    return _result('rate_gate', 'resolved', '仅在已声明的批次规则族与范围内唯一，请核对适用性并确认。',
                   count=count, left=1, rule_text=rule, parameters={'min_samples': m, 'percent': t})


def _named_rows(raw, allowed, field, lower):
    if not isinstance(raw, list) or not lower <= len(raw) <= 64:
        raise ValueError(f'{field}须为{lower}至64项的数组')
    result = {}
    for row in raw:
        _fields(row, ('id', *allowed), field)
        key = row.get('id')
        if (not isinstance(key, str) or not re.fullmatch('[A-Za-z][A-Za-z0-9_-]{0,39}', key)
                or key in ('constructor', 'prototype') or key in result):
            raise ValueError(f'{field}标识须唯一，字母开头，不超过40位，限字母、数字、下划线和连字符')
        result[key] = row
    return result


def _alternatives(spec):
    """The caller supplies decisions, never executable rules or expressions."""
    _fields(spec, ('family', 'cases', 'hypotheses', 'answers'), '候选规则')
    cases = _named_rows(spec.get('cases'), ('prompt',), '边界场景', 1)
    hypotheses = _named_rows(spec.get('hypotheses'), ('rule_text', 'decisions'), '候选假设', 2)
    prompts = {key: _text(row.get('prompt'), '边界场景', 500) for key, row in cases.items()}
    if len(set(prompts.values())) != len(prompts):
        raise ValueError('同一边界场景不能重复定义')
    policies, table = {}, {}
    for key, row in hypotheses.items():
        policies[key] = _text(row.get('rule_text'), '候选规则文本')
        decisions = row.get('decisions')
        _fields(decisions, cases, '候选规则的预测')
        table[key] = {q: _text(decisions.get(q), '每条候选在每个场景的判定', 80) for q in cases}
    if len(set(policies.values())) != len(policies):
        raise ValueError('不同候选须有不同规则文本')
    raw = spec.get('answers', {})
    _fields(raw, cases, '边界回答')
    answers = {key: _text(value, '边界回答', 80) for key, value in raw.items()}
    remaining = [key for key, row in table.items()
                 if all(row[q] == answer for q, answer in answers.items())]
    count = len(hypotheses)
    if not remaining:
        return _result('alternatives', 'conflict', '没有候选能解释全部回答。请核对决策表或补充新假设。',
                       count=count, left=0)
    if len(remaining) == 1:
        winner = remaining[0]
        return _result('alternatives', 'resolved', '仅在已声明的有限假设内唯一，须人工核对决策表和规则文本。',
                       count=count, left=1, selected_id=winner, rule_text=policies[winner])
    splits = []
    for question in cases:
        if question not in answers:
            counts = Counter(table[key][question] for key in remaining)
            if len(counts) > 1:
                splits.append((_score(counts.values()), question, counts))
    if not splits:
        return _result('alternatives', 'ambiguous', '现有边界无法区分剩余假设，需补充能得出不同结论的场景。',
                       count=count, left=len(remaining), needs_more_cases=True)
    _, key, counts = min(splits)
    return _result('alternatives', 'ambiguous', f'已有 {len(remaining)} 套候选假设仍相容，需继续澄清。',
                   count=count, left=len(remaining), questions=[_question(key, prompts[key], counts)])


def assess(rule_check: dict) -> dict:
    """Recompute a policy diagnosis; malformed input isn't a permissive fallback.

    Empty mapping means explicitly not applicable. A task requiring clarification
    must keep that requirement at contract level, not infer it from this result.
    """
    if not isinstance(rule_check, dict):
        raise ValueError('规则澄清须为对象')
    if not rule_check:
        return _result(None, 'not_applicable', '本次未启用规则澄清，不等于已识别业务规则。')
    family = rule_check.get('family')
    if family == 'manual':
        return _manual(rule_check)
    if family == 'rate_gate':
        return _rate_gate(rule_check)
    if family == 'alternatives':
        return _alternatives(rule_check)
    raise ValueError('不支持的业务规则族，请选择人工澄清、批次阈值或有限候选')
