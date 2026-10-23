"""Executable content-quality protocol stored in an immutable rubric version."""
import hashlib
import json
import math


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def content_protocol(schema):
    value = schema.get('task_protocol')
    if value is None:
        return None  # Historical dimension-average runs retain their original semantics.
    if not isinstance(value, dict):
        raise ValueError('任务评价协议必须为对象')
    allowed = {'version', 'kind', 'goal', 'scope', 'usable_criterion', 'thresholds',
               'min_gain', 'min_test_groups', 'max_unknown_ratio', 'primary_metric',
               'output_format', 'statistical_unit', 'unknown_policy', 'search_unknown_signal',
               'max_regression_fraction'}
    if set(value) - allowed:
        raise ValueError('协议包含尚未支持的字段，不能保存后不执行：' + ','.join(sorted(set(value) - allowed)))
    fixed = {'version': 1, 'kind': 'content_quality', 'primary_metric': 'direct_usable_rate',
             'output_format': 'nonempty_text', 'statistical_unit': 'source_group',
             'unknown_policy': 'worst_case_sensitivity', 'search_unknown_signal': 0.0}
    for key, expected in fixed.items():
        if key in value and (type(value[key]) is not type(expected) or value[key] != expected):
            raise ValueError('当前内容协议不支持此配置：' + key)
    texts = {}
    for key in ('goal', 'scope', 'usable_criterion'):
        text = value.get(key)
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError('请填写目标、适用范围和直接可用标准（每项不超过4000字）')
        texts[key] = text.strip()
    dims = [dim['name'] for dim in schema.get('dimensions', [])]
    thresholds = value.get('thresholds')
    if not dims or len(set(dims)) != len(dims) or not isinstance(thresholds, dict) or set(thresholds) != set(dims):
        raise ValueError('可用门槛必须逐项对应全部评价维度，不得遗漏或重复')
    if any(type(n) is not int or not 0 <= n <= 3 for n in thresholds.values()) or not any(thresholds.values()):
        raise ValueError('每项可用门槛须为0至3整数，至少一项大于0')
    from .evaluation import severity_rules
    if not severity_rules(schema):
        raise ValueError('内容协议须明确至少一条严重错误底线，不能用空规则宣称安全')
    gain, unknown = value.get('min_gain', .05), value.get('max_unknown_ratio', .2)
    groups = value.get('min_test_groups', 5)
    if (type(gain) not in (float, int) or not math.isfinite(gain) or not 0 < gain <= 1 or
            type(unknown) not in (float, int) or not math.isfinite(unknown) or not 0 <= unknown <= .2 or
            type(groups) is not int or not 5 <= groups <= 100000):
        raise ValueError('最小改善须在0至1之间，未知比例上限在0至0.2之间，独立来源下限须为5至100000整数')
    result = {**fixed, **texts, 'thresholds': dict(thresholds), 'min_gain': float(gain),
              'min_test_groups': groups, 'max_unknown_ratio': float(unknown)}
    if 'max_regression_fraction' in value:
        limit = value['max_regression_fraction']
        if type(limit) not in (float,int) or not math.isfinite(limit) or not 0 <= limit <= 1:
            raise ValueError('普通质量回退容忍比例必须是0至1的有限数值')
        result['max_regression_fraction'] = float(limit)
    return result


def regression_allowed(count, total, protocol=None):
    """A source-case fraction, not a percentage of only successful evaluations."""
    return count <= (protocol or {}).get('max_regression_fraction', 0.0) * total + 1e-12


def usable(scored, protocol):
    if scored.get('abstain') is not False:
        return None
    if scored.get('severe') is True:
        return False
    scores = scored.get('scores', {})
    if any(type(scores.get(dim)) is not int for dim in protocol['thresholds']):
        return None
    return all(scores[dim] >= threshold for dim, threshold in protocol['thresholds'].items())


def diagnosis(scored, output, schema):
    """Keep observations distinct from unproven causes; no extra judge request."""
    protocol = content_protocol(schema)
    thresholds = protocol['thresholds'] if protocol else {d['name']: 2 for d in schema.get('dimensions', [])}
    unknown = scored.get('abstain') is not False
    observations = [] if unknown else [
        {'type': 'dimension_below_threshold', 'dimension': dim, 'observed': score,
         'required': thresholds[dim]} for dim, score in scored.get('scores', {}).items()
        if dim in thresholds and score < thresholds[dim]]
    return {'version': 1, 'output_hash': digest(output), 'rubric_hash': digest(schema),
            'protocol_hash': digest(protocol) if protocol else None,
            'status': 'unknown' if unknown else 'observed',
            'observations': observations, 'violations': scored.get('violations', []),
            'unknown_reason': scored.get('error') or scored.get('severity_error'),
            'cause_hypotheses': [],
            'next_action': '核查输入资料和评价依据后再决定是否改写' if unknown else '基于观察提出修改假设并复测；归因尚未证实'}
