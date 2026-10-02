"""KamePT's NexusPHP profile and session conventions."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from ..errors import WebAppError
from .nexusphp import (
    NexusPHPDriver, NexusPHPPolicy, SiteStructureChanged,
    _id_from_link, _labeled, _number, parse_size,
)


class KamePTDriver(NexusPHPDriver):
    def __init__(self, values, cancellation=None):
        super().__init__(values, cancellation)
        self.user_id = str(values.get('kamept_user_id') or '').strip()

    def get_account_status(self) -> dict[str, Any]:
        # A configured UID enables direct refresh of the profile. The logged-in
        # header must still identify that same user; a public profile is not a session check.
        path = 'userdetails.php?' + urlencode({'id': self.user_id}) if self.user_id else self.list_url
        response = self._read(path)
        doc = self._document(response)
        info = doc.select_one('#info_block')
        link = next((node for node in info.select('a[href]')
                     if _id_from_link(str(node['href']), 'userdetails.php')), None) if info else None
        if link is None:
            self._session_verified = False
            raise SiteStructureChanged('KamePT 登录账号')
        uid = _id_from_link(str(link['href']), 'userdetails.php')
        if self.user_id and uid != self.user_id:
            self._session_verified = False
            raise WebAppError('KamePT 用户 ID 与当前 Cookie 登录账号不一致')
        if not self.user_id:
            doc = self._document(self._read('userdetails.php?' + urlencode({'id': uid})))
        result = self.parse_account_profile(doc, info, uid, link.get_text(' ', strip=True))
        for key, labels in (('uploading', {'当前做种', '當前做種', 'currently seeding'}),
                            ('downloading', {'当前下载', '當前下載', 'currently leeching'})):
            count = _number(_labeled(doc, labels))
            if count is not None:
                result[key] = count
        details = {'seeding_points': _number(_labeled(doc, {'做种积分', '做種積分'}))}
        hourly_cell = self.profile_cell(doc, '时魔')
        result['hourly_bonus'] = None
        if hourly_cell is not None:
            table = hourly_cell.find('table')
            rows = table.find_all('tr') if table else []
            if len(rows) >= 2:
                headers = [cell.get_text(' ', strip=True) for cell in rows[0].find_all(['td', 'th'], recursive=False)]
                cells = rows[1].find_all(['td', 'th'], recursive=False)
                if '合计' in headers and headers.index('合计') < len(cells):
                    result['hourly_bonus'] = _number(cells[headers.index('合计')].get_text(' ', strip=True))
        level = self.profile_cell(doc, '等级')
        image = level.find('img') if level else None
        if image:
            details['member_title'] = str(image.get('title') or image.get('alt') or '')
        details['join_time'] = _labeled(doc, {'加入日期', 'join date'}) or None
        details['last_login'] = _labeled(doc, {'最近动向', '最近動向', 'last seen'}) or None
        result['site_details'] = {'kamept': details}
        details['examinations'] = self.parse_examinations(doc)
        clients = self.parse_active_clients(doc)
        if clients is not None:
            result['active_clients'] = clients
        return result

    def get_active_examinations(self) -> list[dict[str, Any]]:
        return self.get_account_status()['site_details']['kamept']['examinations']

    @staticmethod
    def parse_examinations(doc) -> list[dict[str, Any]]:
        """Read the authenticated examination banner, without guessing from its absence."""
        items = []
        for banner in doc.select('.msg-alert'):
            text = banner.get_text('\n', strip=True)
            title = re.search(r'名称[：:]\s*([^\n]+)', text)
            if not title or '考核' not in title[1]:
                continue
            dates = re.search(r'时间[：:]\s*(\d{4}-\d{2}-\d{2} [\d:]+)\s*~\s*(\d{4}-\d{2}-\d{2} [\d:]+)', text)
            # Inline status spans can insert a newline; keep each indicator intact.
            flattened = banner.get_text(' ', strip=True)
            indicators = re.findall(
                r'指标\s*\d+[：:]\s*(.+?),\s*要求[：:]\s*(.+?),\s*当前[：:]\s*(.+?),\s*结果[：:]\s*([^\s]+)', flattened,
            )
            if not dates or not indicators or len(indicators) != len(re.findall(r'指标\s*\d+[：:]', flattened)):
                raise SiteStructureChanged('KamePT 新手考核')
            goals = []
            for label, target, current, outcome in indicators:
                def numeric(value):
                    size = parse_size(value)
                    if size is not None:
                        return size
                    if re.fullmatch(r'[\d,]+(?:\.\d+)?', value.strip()):
                        return _number(value)
                    return None

                passed = (True if outcome.rstrip('!！。') in {'通过', '已通过'} else
                          False if outcome.rstrip('!！。') in {'未通过', '不通过'} else None)
                goals.append({'label': label.strip(), 'current': numeric(current), 'target': numeric(target),
                              'current_text': current.strip(), 'target_text': target.strip(), 'passed': passed})
            items.append({
                'id': f'{title[1]}:{dates[1]}:{dates[2]}', 'title': title[1].strip(),
                'start_at': dates[1], 'end_at': dates[2], 'goals': goals,
                'status': 'PASSED' if all(goal['passed'] is True for goal in goals) else 'ONGOING',
            })
        return items

    @staticmethod
    def profile_cell(doc, label):
        node = next((node for node in doc.select('td.rowhead')
                     if node.get_text(' ', strip=True).strip(' :：') == label), None)
        return node.find_next_sibling('td') if node else None

    @classmethod
    def parse_active_clients(cls, doc) -> list[dict[str, Any]] | None:
        cell = cls.profile_cell(doc, 'BT客户端')
        if cell is None:
            return None
        table = cell.find('table')
        if table is None:
            return [] if cell.get_text(' ', strip=True) in {'', '-', '—', '无', '暂无'} else None
        rows = [row for row in table.find_all('tr') if row.find_parent('table') is table]
        if not rows:
            return []
        headers = [node.get_text(' ', strip=True).strip().casefold()
                   for node in rows[0].find_all(['td', 'th'], recursive=False)]
        required = {'agent', 'ipv4', 'ipv6', 'port'}
        if not required.issubset(headers):
            return None
        indices = {name: headers.index(name) for name in required}
        clients, seen = [], set()
        for row in rows[1:]:
            cells = row.find_all(['td', 'th'], recursive=False)
            if len(cells) <= max(indices.values()):
                continue
            values = {name: cells[index].get_text(' ', strip=True) for name, index in indices.items()}
            addresses = {}
            for field, version in (('ipv4', 4), ('ipv6', 6)):
                try:
                    address = ipaddress.ip_address(values[field])
                    addresses['ip' if version == 4 else 'ipv6'] = str(address) if address.version == version else ''
                except ValueError:
                    addresses['ip' if version == 4 else 'ipv6'] = ''
            if not any(addresses.values()):
                continue
            raw_port = values['port']
            port = int(raw_port) if raw_port.isascii() and raw_port.isdigit() else None
            port = port if port is not None and 1 <= port <= 65535 else None
            identity = (values['agent'], addresses['ip'], addresses['ipv6'], port)
            if identity in seen:
                continue
            seen.add(identity)
            clients.append({'agent': values['agent'], **addresses, 'port': port})
        return clients

    def test_connection(self) -> dict[str, Any]:
        account = self.get_account_status()
        return {'message': 'KamePT 登录与账号页面读取正常', 'username': account['username']}


@dataclass(frozen=True)
class KamePTPolicy(NexusPHPPolicy):
    adapter_type: str = 'kamept'
    supports_active_clients: bool = True
    supports_examinations: bool = True

    def account_cache_key(self, values: dict[str, Any]) -> tuple[str, ...]:
        return (*super().account_cache_key(values), str(values.get('kamept_user_id') or ''))
