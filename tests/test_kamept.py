"""Synthetic KamePT layout, account identity, and session persistence checks."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from bs4 import BeautifulSoup

from webapp.drivers.browser import BrowserResponse
from webapp.drivers.factory import SiteFactory
from webapp.errors import WebAppError
from webapp.settings import SettingsStore
from webapp.sites.kamept import KamePTDriver
from webapp.sites.nexusphp import SiteLoginRequired
from webapp.sites.registry import SiteRegistry
from webapp.sites.settings_view import SiteSettingsView

PROFILE = '''<div id="info_block"><a href="userdetails.php?id=42">fixture-user</a>
<span class="color_ratio">Ratio</span> 2.0</div><h1>fixture-user</h1>
<table>
<tr><td class="rowhead">传输</td><td><table><tr>
<td><strong>上传量</strong> 20 GB</td><td><strong>下载量</strong> 10 GB</td></tr>
<tr><td><strong>实际上传量</strong> 999 GB</td><td><strong>实际下载量</strong> 888 GB</td></tr></table></td></tr>
<tr><td class="rowhead">魔力值</td><td>1,234.5</td></tr>
<tr><td class="rowhead">做种积分</td><td>678.9</td></tr>
<tr><td class="rowhead">时魔</td><td><table><tr><td>数量</td><td>基础魔力</td><td>合计</td></tr>
<tr><td>200</td><td>12.3</td><td>45.6</td></tr></table></td></tr>
<tr><td class="rowhead">等级</td><td><img title="Power User" alt="class"></td></tr>
<tr><td class="rowhead">加入日期</td><td>2026-01-02</td></tr>
<tr><td class="rowhead">当前做种</td><td><a><img class="plus"></a><u>23</u><div></div></td></tr>
<tr><td class="rowhead">当前下载</td><td><u>4</u></td></tr></table>'''

EXAM = '''<div class="msg-alert"><b><a href="messages.php"><font>名称：新手考核测试版<br>
时间：2026-10-01 00:00:00 ~ 2026-10-31 00:00:00<br>
指标1：做种积分增量, 要求：3,000 , 当前：1, 结果：<span>未通过！</span></font></a></b></div>'''


class KamePTTests(unittest.TestCase):
    def test_detail_promotion_normal_charging_and_only_free_badges_pass_filter(self):
        from datetime import datetime, timezone
        from webapp.brushing.rules import evaluate_candidate
        from webapp.formatting import format_discount
        from webapp.sites.nexusphp import NexusPHPDriver, NexusPHPPolicy

        fixture = (Path(__file__).parent / 'fixtures/nexusphp/details.html').read_text()
        for driver_type in (KamePTDriver, NexusPHPDriver):
            for badge, discount, down, up in (
                ('', 'NORMAL', 1, 1), ('free', 'FREE', 0, 1),
                ('twoupfree', 'FREE_2X', 0, 2), ('twoup', '_2X', 1, 2),
                ('halfdown', 'PERCENT_50', .5, 1),
                ('twouphalfdown', '_2X_PERCENT_50', .5, 2),
                ('thirtypercent', 'PERCENT_30', .3, 1),
            ):
                with self.subTest(driver=driver_type.__name__, badge=badge):
                    driver = driver_type({'nexusphp_url': 'https://kamept.com',
                                          'nexusphp_cookie': 'session=synthetic',
                                          'nexusphp_request_delay_seconds': 0})
                    self.addCleanup(driver.close)
                    html = fixture.replace('class="free"', f'class="{badge}"')
                    html += '<div id="info_block"><a href="userdetails.php?id=42">fixture</a></div>'
                    response = BrowserResponse('https://kamept.com/details.php?id=701', 200,
                                               html.encode(), 'text/html')
                    with patch.object(driver.browser, 'request', return_value=response):
                        torrent = driver.get_torrent('701')
                    self.assertEqual((torrent.discount, torrent.download_multiplier,
                                      torrent.upload_multiplier), (discount, down, up))
                    self.assertNotIn('promotion_diagnostics', torrent.raw)
                    decision = evaluate_candidate(torrent, {
                        'brush_free_only': True, 'brush_seed_publish_before_hours': 0,
                        'common_free_remaining_hours': 0,
                    }, datetime(2026, 10, 2, tzinfo=timezone.utc))
                    self.assertEqual('非免费' in decision.reasons, down != 0)
                    self.assertEqual(NexusPHPPolicy('fixture', 'Fixture').discount_is_free(discount), down == 0)
        self.assertEqual(format_discount('NORMAL'), '正常计费')

    def test_exam_banner_is_normalized_without_changing_generic_account_fields(self):
        driver = self.driver()
        with patch.object(driver.browser, 'request', return_value=self.response(PROFILE + EXAM)):
            result = driver.get_account_status()
        exam = result['site_details']['kamept']['examinations'][0]
        self.assertEqual(exam['title'], '新手考核测试版')
        self.assertEqual(exam['status'], 'ONGOING')
        self.assertEqual(exam['goals'][0]['target'], 3000)
        self.assertEqual(exam['goals'][0]['current'], 1)
        self.assertFalse(exam['goals'][0]['passed'])
        self.assertNotIn('seeding_points', result)
        self.assertTrue(SiteRegistry.create({'site_id': 'kame', 'name': 'Kame', 'adapter_type': 'kamept'}).supports_examinations)

    def test_exam_requires_all_explicit_pass_results_and_keeps_unknowns(self):
        passed = EXAM.replace('当前：1,', '当前：3,001,').replace('未通过！', '通过！')
        mixed = passed.replace('</font>', '<br>指标2：上传量增量, 要求：10 GiB, 当前：5 GiB, 结果：未通过！</font>')
        unknown = passed.replace('通过！', '暂未统计').replace('当前：3,001,', '当前：未知,')
        for html, expected in [(passed, 'PASSED'), (mixed, 'ONGOING'), (unknown, 'ONGOING')]:
            with self.subTest(expected=expected):
                result = KamePTDriver.parse_examinations(BeautifulSoup(html, 'html.parser'))[0]
                self.assertEqual(result['status'], expected)
                if html == mixed:
                    self.assertEqual(result['goals'][1]['current'], 5 * 1024**3)
                if html == unknown:
                    self.assertIsNone(result['goals'][0]['current'])
                    self.assertIsNone(result['goals'][0]['passed'])

    def test_absent_exam_is_empty_and_partial_exam_is_an_error_never_passed(self):
        from webapp.sites.nexusphp import SiteStructureChanged
        self.assertEqual(KamePTDriver.parse_examinations(BeautifulSoup(PROFILE, 'html.parser')), [])
        for html in (EXAM.replace('要求：3,000', '目标发生变化'),
                     EXAM.replace('2026-10-31 00:00:00', '未知'),
                     EXAM.replace('</font>', '<br>指标2：无法识别</font>')):
            with self.subTest(html=html), self.assertRaises(SiteStructureChanged):
                KamePTDriver.parse_examinations(BeautifulSoup(html, 'html.parser'))

    def driver(self, **values):
        driver = KamePTDriver({'nexusphp_url': 'https://kamept.com', 'nexusphp_cookie': 'session=old',
                              'nexusphp_request_delay_seconds': 0, 'kamept_user_id': '42', **values})
        self.addCleanup(driver.close)
        return driver

    def response(self, html=PROFILE):
        return BrowserResponse('https://kamept.com/userdetails.php?id=42', 200, html.encode(), 'text/html')

    def test_direct_profile_parses_credited_transfer_hourly_total_and_activity(self):
        driver = self.driver()
        with patch.object(driver.browser, 'request', return_value=self.response()) as request:
            result = driver.get_account_status()
        self.assertEqual(request.call_count, 1)
        self.assertTrue(request.call_args.args[0].endswith('userdetails.php?id=42'))
        self.assertEqual(result['uid'], '42')
        self.assertEqual(result['username'], 'fixture-user')
        self.assertEqual(result['uploaded'], 20 * 1024**3)
        self.assertEqual(result['downloaded'], 10 * 1024**3)
        self.assertEqual(result['bonus'], 1234.5)
        self.assertEqual(result['site_details']['kamept']['seeding_points'], 678.9)
        self.assertEqual(result['hourly_bonus'], 45.6)
        self.assertEqual((result['uploading'], result['downloading']), (23, 4))
        self.assertEqual(result['site_details']['kamept']['member_title'], 'Power User')

    def test_automatic_uid_discovery_and_missing_statistics_remain_unknown(self):
        driver = self.driver(kamept_user_id='')
        html = PROFILE.replace('<td>45.6</td>', '<td>unavailable</td>')
        with patch.object(driver.browser, 'request', return_value=self.response(html)) as request:
            result = driver.get_account_status()
        self.assertEqual(request.call_count, 2)
        self.assertIsNone(result['hourly_bonus'])

    def test_ajax_only_activity_uses_header_counts_and_chinese_unlimited_ratio(self):
        driver = self.driver()
        html = PROFILE.replace('Ratio</span> 2.0', 'Ratio</span> 无限 <img class="arrowup">10 <img class="arrowdown">4')
        html = html.replace('<u>23</u>', '<u>[显示/隐藏]</u>').replace('<u>4</u>', '<u>[显示/隐藏]</u>')
        with patch.object(driver.browser, 'request', return_value=self.response(html)):
            result = driver.get_account_status()
        self.assertEqual(result['share_rate'], 'inf')
        self.assertEqual((result['uploading'], result['downloading']), (10, 4))

    def test_client_table_maps_addresses_ports_and_deduplicates_identical_rows(self):
        driver = self.driver()
        table = '<tr><td class="rowhead">BT客户端</td><td><table><tr><td>Agent</td><td>IPV4</td><td>IPV6</td><td>Port</td></tr>'
        row = '<tr><td>qBittorrent/5.0</td><td><span class="hidden-text">192.0.2.10</span></td><td><span class="hidden-text">2001:db8::10</span></td><td>51413</td></tr>'
        table += row * 2 + '<tr><td>Transmission/4</td><td>—</td><td>2001:db8::20</td><td>invalid-123</td></tr>'
        table += '<tr><td>Invalid</td><td>bad-address</td><td>—</td><td>0</td></tr></table></td></tr>'
        html = PROFILE + '<table>' + table + '</table>'
        with patch.object(driver.browser, 'request', return_value=self.response(html)):
            result = driver.get_account_status()
        self.assertEqual(len(result['active_clients']), 2)
        client = result['active_clients'][0]
        self.assertEqual((client['agent'], client['ip'], client['ipv6'], client['port']),
                         ('qBittorrent/5.0', '192.0.2.10', '2001:db8::10', 51413))
        self.assertNotIn('ip_seedbox', client)
        self.assertIsNone(result['active_clients'][1]['port'])
        self.assertTrue(SiteRegistry.create({'site_id': 'kame', 'name': 'Kame', 'adapter_type': 'kamept'}).supports_active_clients)
        self.assertNotIn('profile_details', result)
        self.assertNotIn('seeding_points', result)

    def test_wrong_uid_and_logged_out_pages_never_save_cookie(self):
        for html, expected in [(PROFILE.replace('id=42', 'id=99'), WebAppError),
                               ('<form action="takelogin.php"><input type="password"></form>', SiteLoginRequired)]:
            with self.subTest(expected=expected):
                driver = self.driver()
                driver.cookie_saver = Mock()
                with patch.object(driver.browser, 'request', return_value=self.response(html)), self.assertRaises(expected):
                    driver.get_account_status()
                driver.close()
                driver.cookie_saver.assert_not_called()

    def test_rotated_cookie_saved_only_after_verified_read_and_auto_refresh_enabled(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                driver = self.driver(nexusphp_auto_refresh_cookie=enabled)
                driver.cookie_saver = Mock(return_value=True)
                with patch.object(driver.browser, 'request', return_value=self.response()), \
                        patch.object(driver.browser, 'cookie_header', return_value='session=new'):
                    driver.get_account_status()
                    driver.close()
                if enabled:
                    driver.cookie_saver.assert_called_once_with('session=new', expected_cookie='session=old', expected_url='https://kamept.com/')
                else:
                    driver.cookie_saver.assert_not_called()

    def test_settings_migrate_existing_kame_site_without_changing_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / 'settings.json')
            site = store.create_site({'adapter_type': 'nexusphp', 'name': 'Kame', 'settings': {
                'nexusphp_url': 'https://kamept.com', 'nexusphp_cookie': 'session=old', 'qbit_tag': 'original-tag',
            }})
            migrated = store.load()['site_configs'][site['site_id']]
            self.assertEqual(migrated['adapter_type'], 'kamept')
            self.assertEqual(migrated['settings']['qbit_tag'], 'original-tag')
            self.assertEqual(SiteRegistry.create(migrated).adapter_type, 'kamept')
            view = SiteSettingsView(store, site['site_id'])
            driver = SiteFactory.create(view.load(), 'kamept')
            self.addCleanup(driver.close)
            self.assertIsInstance(driver, KamePTDriver)
            self.assertEqual(view.load()['brush_category'], '刷流')
            store.update_site(site['site_id'], {'settings': {'qbit_category': 'custom', 'kamept_user_id': '42'}})
            self.assertEqual(view.load()['brush_category'], 'custom')
            self.assertNotIn('session=old', json.dumps(store.site_configs()))
            for uid in ('-1', 'abc', '0', '１２'):
                with self.assertRaises(WebAppError):
                    store.update_site(site['site_id'], {'settings': {'kamept_user_id': uid}})

    def test_cookie_rotation_cannot_overwrite_manual_edit_disable_delete_or_other_url(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / 'settings.json')
            site = store.create_site({'adapter_type': 'kamept', 'name': 'Kame', 'settings': {'nexusphp_cookie': 'session=old'}})
            save = lambda cookie, old='session=old': store.save_site_cookie(site['site_id'], cookie, expected_cookie=old, expected_url='https://kamept.com')
            self.assertTrue(save('session=rotated'))
            self.assertFalse(save('session=stale'))
            store.update_site(site['site_id'], {'settings': {'nexusphp_cookie': 'session=manual'}})
            self.assertFalse(save('session=stale', 'session=rotated'))
            store.update_site(site['site_id'], {'settings': {'nexusphp_auto_refresh_cookie': False}})
            self.assertFalse(save('session=new', 'session=manual'))
            store.update_site(site['site_id'], {'settings': {'nexusphp_auto_refresh_cookie': True, 'nexusphp_url': 'https://other.invalid'}})
            self.assertFalse(save('session=new', 'session=manual'))
            store.delete_site(site['site_id'])
            self.assertFalse(save('session=new', 'session=manual'))
