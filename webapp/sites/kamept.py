"""KamePT's NexusPHP profile and session conventions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from ..errors import WebAppError
from .nexusphp import (
    NexusPHPDriver, NexusPHPPolicy, SiteStructureChanged,
    _id_from_link, _labeled, _number,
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
        result['seeding_points'] = _number(_labeled(doc, {'做种积分', '做種積分'}))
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
        details = result['profile_details']
        level = self.profile_cell(doc, '等级')
        image = level.find('img') if level else None
        if image:
            details['member_title'] = str(image.get('title') or image.get('alt') or '')
        details['join_time'] = _labeled(doc, {'加入日期', 'join date'}) or None
        return result

    @staticmethod
    def profile_cell(doc, label):
        node = next((node for node in doc.select('td.rowhead')
                     if node.get_text(' ', strip=True).strip(' :：') == label), None)
        return node.find_next_sibling('td') if node else None

    def test_connection(self) -> dict[str, Any]:
        account = self.get_account_status()
        return {'message': 'KamePT 登录与账号页面读取正常', 'username': account['username']}


@dataclass(frozen=True)
class KamePTPolicy(NexusPHPPolicy):
    adapter_type: str = 'kamept'

    def account_cache_key(self, values: dict[str, Any]) -> tuple[str, ...]:
        return (*super().account_cache_key(values), str(values.get('kamept_user_id') or ''))
