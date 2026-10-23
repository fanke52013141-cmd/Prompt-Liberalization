"""Reusable project launch settings; secrets remain in connection storage."""
import json
import math

from .core import BizError, canonical_hash
from .db import get_db
from .domain import ProjectsService
from .ledger import BudgetState, validate_money_budget_needs_prices

ROLES = ('generation', 'evaluation', 'optimizer')


class ExecutionSettings:
    def __init__(self, db=None):
        self.db = db or get_db()

    def view(self, pid):
        project = ProjectsService(self.db).get(pid)
        connections = self.db.one("SELECT value_json FROM settings WHERE key='connections'")
        connections = json.loads(connections[0]) if connections else []
        # A first visit stays explicitly in demo mode. Never choose a paid
        # connection merely because it was added to global settings.
        default = next((c for c in connections if c['provider'] == 'mock'), None)
        config = project['contract'].get('execution_settings') or {
            'models': {role: {'connection_id': default['id'] if default else '', 'params': {}} for role in ROLES},
            'budget': {'mode': 'token', 'total_limit': 2000000, 'search_limit': 1200000, 'acceptance_limit': 600000}}
        return {'config': config, 'context_hash': canonical_hash(config),
                'saved': 'execution_settings' in project['contract']}

    def normalize(self, body):
        if not isinstance(body, dict) or set(body) != {'models','budget'}:
            raise BizError('EXECUTION_SETTINGS_INVALID', '请提供三个角色的模型及预算', status=422)
        models = body['models']
        if not isinstance(models, dict) or set(models) != set(ROLES):
            raise BizError('EXECUTION_SETTINGS_INVALID', '请分别配置出结果、检查结果和改提示词三个角色', status=422)
        connections = {c['id']:c for c in json.loads(self.db.one("SELECT value_json FROM settings WHERE key='connections'")[0])}
        normalized = {}
        for role in ROLES:
            value = models[role]
            if not isinstance(value, dict) or set(value) - {'connection_id','model','params'}:
                raise BizError('EXECUTION_SETTINGS_INVALID', '角色配置只接受连接、模型和参数，不能保存密钥', status=422)
            conn = connections.get(value.get('connection_id'))
            if not conn or conn.get('provider') not in ('mock','openai_compat'):
                raise BizError('CONNECTION_NOT_FOUND', '请选择有效的模型连接', status=422)
            model = value.get('model') or conn.get('model')
            if not isinstance(model,str) or not model.strip():
                raise BizError('EXECUTION_SETTINGS_INVALID', '模型名称不能为空', status=422)
            params = value.get('params', {})
            if not isinstance(params,dict) or set(params) - {'temperature','top_p','max_tokens','seed'}:
                raise BizError('EXECUTION_SETTINGS_INVALID', '参数只支持temperature、top_p、max_tokens、seed', status=422)
            for key,n in params.items():
                if type(n) not in (int,float) or not math.isfinite(n):
                    raise BizError('EXECUTION_SETTINGS_INVALID', '模型参数必须是有限数值', status=422)
                valid = (0 <= n <= 2 if key == 'temperature' else 0 < n <= 1 if key == 'top_p'
                         else type(n) is int and (n > 0 if key == 'max_tokens' else True))
                if not valid or key in conn.get('unsupported_params', []):
                    raise BizError('EXECUTION_SETTINGS_INVALID', '参数取值或连接支持范围不符：'+key, status=422)
            normalized[role] = {'connection_id':conn['id'],'model':model.strip(),'params':dict(params)}
        budget = body['budget']
        if not isinstance(budget,dict) or set(budget) != {'mode','total_limit','search_limit','acceptance_limit'}:
            raise BizError('EXECUTION_SETTINGS_INVALID', '请填写预算模式、总额、搜索额度和验收预留', status=422)
        state = BudgetState(budget)
        state.validate()
        prices = self.db.one("SELECT value_json FROM settings WHERE key='prices'")
        validate_money_budget_needs_prices(budget, normalized, json.loads(prices[0]) if prices else {})
        return {'models':normalized,'budget':{key:state.to_json()[key] for key in budget}}

    def save(self, pid, body):
        if not isinstance(body,dict) or set(body) != {'config','context_hash'}:
            raise BizError('EXECUTION_SETTINGS_INVALID', '请提交运行设置及当前页面校验信息', status=422)
        with self.db.tx() as conn:
            conn.execute('BEGIN IMMEDIATE')
            project = ProjectsService(self.db).ensure_active(pid)
            if body.get('context_hash') != self.view(pid)['context_hash']:
                raise BizError('EXECUTION_SETTINGS_CHANGED', '运行设置已变化，请刷新后再保存', status=409)
            config = self.normalize(body.get('config'))
            contract = {**project['contract'], 'execution_settings':config}
            conn.execute('UPDATE projects SET contract_json=? WHERE id=?', (json.dumps(contract,ensure_ascii=False),pid))
            return self.view(pid)
