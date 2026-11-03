"""Effective free status includes active M-Team site-wide promotion rules."""
import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path

from webapp.drivers.mteams import MTeamsDriver
from webapp.brushing.rules import evaluate_candidate
from webapp.storage.brush import BrushStateStore

NOW=datetime(2026,11,3,7,0,tzinfo=timezone.utc)


def sample():
    return {'name':'Synthetic promotion sample','size':2*1024**3,'category':'401','team':'9',
            'createdDate':'2026-11-03 15:00:00','status':{'discount':'PERCENT_50','discountEndTime':None,
            'seeders':'71','leechers':'94','toppingLevel':'0','mallSingleFree':None,
            'promotionRule':{'discount':'FREE','startTime':'2026-11-01 00:00:00',
                             'endTime':'2026-11-03 23:59:59','categories':[],'teams':[]}}}


class MTeamPromotionTests(unittest.TestCase):
    def normalize(self, data, now=NOW):
        return MTeamsDriver.normalize_torrent('123',data,now=now)

    def test_active_global_free_overrides_half_price_and_has_real_expiry(self):
        c=self.normalize(sample())
        self.assertEqual(c.discount,'FREE')
        self.assertEqual(c.download_multiplier,0)
        self.assertEqual(c.discount_end_at,'2026-11-03T15:59:59+00:00')
        self.assertEqual(c.discount_end_status,'expires_at')
        self.assertEqual(c.raw['promotion_source'],'promotionRule')
        decision=evaluate_candidate(c,{'common_free_remaining_hours':8,'brush_seed_publish_before_hours':24,
                                      'brush_downloaders_to_seeders_ratio':1},NOW)
        self.assertFalse(decision.reasons)

    def test_minimum_remaining_time_still_applies_during_sitewide_free(self):
        c=self.normalize(sample())
        decision=evaluate_candidate(c,{'common_free_remaining_hours':8},NOW.replace(hour=8))
        self.assertTrue(any('剩余免费时间不足' in reason for reason in decision.reasons))

    def test_future_expired_disabled_and_malformed_events_do_not_grant_free(self):
        for changes in ({'startTime':'2026-11-04 00:00:00'}, {'endTime':'2026-11-03 15:00:00'},
                        {'enabled':False},{'endTime':'invalid'},{'startTime':'invalid'},{'discount':'UNKNOWN'}):
            with self.subTest(changes=changes):
                data=sample();data['status']['promotionRule'].update(changes)
                self.assertEqual(self.normalize(data).download_multiplier,.5)

    def test_scoped_rules_require_matching_category_and_team(self):
        data=sample();rule=data['status']['promotionRule']
        rule['categories']=['402'];self.assertEqual(self.normalize(data).download_multiplier,.5)
        rule['categories']=[{'id':'401'}];rule['teams']=['other']
        self.assertEqual(self.normalize(data).download_multiplier,.5)
        rule['teams']=[{'id':'9'}];self.assertEqual(self.normalize(data).download_multiplier,0)

    def test_existing_double_upload_and_longer_individual_free_are_preserved(self):
        data=sample();data['status']['discount']='_2X_PERCENT_50'
        c=self.normalize(data);self.assertEqual((c.download_multiplier,c.upload_multiplier),(0,2))
        data['status'].update(discount='FREE',discountEndTime='2026-11-05 23:59:59')
        self.assertEqual(self.normalize(data).discount_end_at,'2026-11-05T15:59:59+00:00')

    def test_explicit_permanent_free_is_not_shortened_by_a_global_event(self):
        data=sample();data['status'].update(discount='FREE',discountPermanent=True)
        self.assertEqual(self.normalize(data).discount_end_status,'unlimited')

    def test_event_without_deadline_remains_unknown_not_permanent(self):
        data=sample();data['status']['promotionRule']['endTime']=None
        c=self.normalize(data)
        self.assertEqual(c.download_multiplier,0)
        self.assertEqual(c.discount_end_status,'unknown')

    def test_event_boundary_and_missing_rule_preserve_original_discount(self):
        data=sample();data['status']['promotionRule']=None
        self.assertEqual(self.normalize(data).download_multiplier,.5)
        data=sample()
        self.assertEqual(self.normalize(data,datetime(2026,10,31,16,0,tzinfo=timezone.utc)).download_multiplier,0)
        self.assertEqual(self.normalize(data,datetime(2026,11,3,15,59,59,tzinfo=timezone.utc)).download_multiplier,.5)

    def test_upgrade_invalidates_old_non_free_rejections_even_without_startup_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            store=BrushStateStore(Path(directory)/'state.sqlite3')
            store.prepare_rss_cache(reset_daily=False)
            store.cache_rejection('123','非免费',480)
            with store._connection() as c:
                c.execute("UPDATE brush_meta SET value='4' WHERE key='rss_rejection_rules_version'")
            self.assertEqual(store.cached_rejection('123'),'非免费')
            store.prepare_rss_cache(reset_daily=False)
            self.assertIsNone(store.cached_rejection('123'))
