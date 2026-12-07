"""Offline rule package/profile checks, not a PromQL interpreter."""
import json
from pathlib import Path
import unittest

from service.sre_sources import SourceError, decode_matrix
from service.sre_rule_contract import check_package, fixture_matrix, source_profile
from service.sre_sources import validate_bucket_ends

PACKAGE = Path(__file__).resolve().parent / 'fixtures' / 'prometheus'


class RuleContractTests(unittest.TestCase):
    def bucket(self, end=180, **values):
        bucket = dict(tenant='hq', service='checkout-preprod', sli='availability',
                      bucket=str(end), end=end, good=99, total=100,
                      recorded_at=end+55, scraped_at=end+54, producers=1)
        bucket.update(values)
        return bucket

    def matrix(self, buckets, start=180, end=180):
        return fixture_matrix(buckets, 'hq', 'checkout-preprod', 'availability', start, end)

    def test_package_parses_offline_and_matches_rendered_profile(self):
        result = check_package(PACKAGE)
        self.assertGreaterEqual(result['fixtures'], 6)
        config = json.loads((PACKAGE/'source-config.json').read_text())
        self.assertEqual(config, source_profile('hq', 'checkout-preprod', 'prom-closed-v1'))
        self.assertFalse(config['enabled'])
        self.assertTrue(config['token_required'])
        self.assertEqual(config['settle_seconds'], 60)
        self.assertEqual(config['step_seconds'], 60)
        self.assertFalse({'url','token','password'} & set(config))
        docs = Path(__file__).resolve().parents[2] / 'docs' / 'prometheus'
        if docs.is_dir():
            for source in PACKAGE.iterdir():
                self.assertEqual(source.read_bytes(), (docs/source.name).read_bytes(), source.name)

    def test_closed_bucket_matches_end_without_shifting_next_bucket(self):
        rows = [self.bucket(120, good=9, total=10), self.bucket(180)]
        matrix = self.matrix(rows, 120, 180)
        buckets, errors = decode_matrix(matrix, 'hq', 'checkout-preprod', 120, 180, 60)
        self.assertEqual(errors, [])
        self.assertEqual([row['good'] for row in buckets], [9,99])
        self.assertEqual([row['ts'] for row in buckets], [120,180])

    def test_missing_and_mismatched_labels_do_not_create_healthy_counts(self):
        for values in ({'tenant':'other'}, {'service':'other'}, {'sli':'latency'}, {'bucket':'120'}):
            matrix = self.matrix([self.bucket(**values)])
            rows, errors = decode_matrix(matrix, 'hq', 'checkout-preprod', 180, 180, 60)
            self.assertEqual(rows, [])
            self.assertIn('empty_data', errors)
        matrix = self.matrix([self.bucket()])
        matrix['data']['result'][0]['metric']['tenant'] = 'other'
        with self.assertRaises(SourceError):
            decode_matrix(matrix, 'hq', 'checkout-preprod', 180, 180, 60)

    def test_stale_recording_or_raw_samples_are_filtered(self):
        for values in ({'recorded_at':224}, {'scraped_at':219}, {'recorded_at':241}):
            rows, errors = decode_matrix(self.matrix([self.bucket(**values)]),
                                          'hq', 'checkout-preprod', 180, 180, 60)
            self.assertFalse(rows)
            self.assertIn('empty_data', errors)

    def test_exact_freshness_boundary_and_duplicate_producers(self):
        matrix = self.matrix([self.bucket(recorded_at=225, scraped_at=210)])
        self.assertFalse(decode_matrix(matrix, 'hq', 'checkout-preprod', 180, 180, 60)[1])
        for buckets in ([self.bucket(producers=2)], [self.bucket(),self.bucket()]):
            self.assertIn('empty_data', decode_matrix(self.matrix(buckets), 'hq', 'checkout-preprod',180,180,60)[1])

    def test_fraction_and_non_bucket_counts_remain_invalid(self):
        with self.assertRaises(SourceError):
            decode_matrix(self.matrix([self.bucket(good=98.5)]), 'hq','checkout-preprod',180,180,60)

    def test_profile_queries_have_exact_bucket_and_freshness_guards(self):
        config = source_profile('hq', 'checkout-preprod', 'prom-closed-v1')
        for query in config['queries'].values():
            self.assertIn('offset -60s', query)
            self.assertIn('== time()', query)
            self.assertIn('timestamp(', query)
            self.assertIn('count by (tenant,service,outcome)', query)
            self.assertLessEqual(len(query), 2000)
            for wrong in ('increase(', 'rate(', 'round('):
                self.assertNotIn(wrong, query)

    def test_settlement_is_applied_to_real_adapter_and_frozen(self):
        from test_sre_sources import SourceTests
        fixture = SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.now += 59
        config = fixture.configure(settle_seconds=60)
        self.assertEqual(config['settle_seconds'],60)
        result = fixture.collect()
        self.assertEqual(result['health']['status'],'healthy')
        self.assertEqual(result['health']['latest_sample'],fixture.now-119)
        self.assertEqual(int(fixture.calls[0][1]['end'][0]),fixture.now-119)
        with self.assertRaises(ValueError):
            fixture.configure(settle_seconds=0)
        fixture.repo.conn.close()
        fixture.open()
        row = fixture.pilot.get('hq','observation_source','checkout/prom')
        self.assertEqual(row['settle_seconds'],60)

    def test_invalid_settlement_is_rejected_before_collection(self):
        from test_sre_sources import SourceTests
        fixture = SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for value in (-1, 1, 120, True, 60.5):
            with self.assertRaises(ValueError):
                fixture.configure(settle_seconds=value)
        self.assertFalse(fixture.calls)

    def test_bucket_end_metadata_must_match_each_requested_timestamp(self):
        body = self.matrix([self.bucket()])
        for series in body['data']['result']:
            series['values'] = [[180,'180']]
        validate_bucket_ends(body,'hq','checkout-preprod',180,180,60)
        body['data']['result'][0]['values'][0][1] = '120'
        with self.assertRaises(SourceError):
            validate_bucket_ends(body,'hq','checkout-preprod',180,180,60)

    def test_missing_metadata_discards_whole_strict_batch(self):
        from test_sre_sources import SourceTests
        from unittest.mock import patch
        from service.sre_sources import fetch
        fixture = SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.configure(settle_seconds=60, bucket_end_queries={'availability':'bucket_meta'})
        def response(base,token,query,start,end,step,timeout):
            if query == 'bucket_meta':
                return {'status':'success','data':{'resultType':'matrix','result':[]}}
            return fetch(base,token,query,start,end,step,timeout)
        with patch('service.sre_sources.fetch', side_effect=response):
            result = fixture.collect()
        self.assertEqual(result['health']['status'],'degraded')
        self.assertFalse(fixture.pilot.rows('hq','sample','checkout'))

    def test_valid_strict_metadata_import_and_changed_end_rejection(self):
        from test_sre_sources import SourceTests
        from unittest.mock import patch
        from service.sre_sources import fetch
        fixture = SourceTests('test_real_http_auth_counts_labels_and_health')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.configure(settle_seconds=60,bucket_end_queries={'availability':'bucket_meta'})
        wrong = [False]
        def response(base,token,query,start,end,step,timeout):
            if query != 'bucket_meta':
                return fetch(base,token,query,start,end,step,timeout)
            series = [{'metric':{'tenant':'hq','service':'checkout','outcome':outcome},
                       'values':[[ts,str(ts-60 if wrong[0] else ts)] for ts in range(start,end+1,step)]}
                      for outcome in ('good','total')]
            return {'status':'success','data':{'resultType':'matrix','result':series}}
        with patch('service.sre_sources.fetch', side_effect=response):
            result = fixture.collect()
            self.assertEqual(result['health']['status'],'healthy')
            self.assertEqual(result['health']['attempts'],2)
            samples = fixture.pilot.rows('hq','sample','checkout')
            self.assertEqual(len(samples),5)
            self.assertTrue(all(row['bucket_end_verified'] for row in samples))
            wrong[0] = True
            fixture.now += 60
            result = fixture.collect()
        self.assertEqual(result['health']['reason'],'bucket_end_mismatch')
        self.assertEqual(len(fixture.pilot.rows('hq','sample','checkout')),5)
        with self.assertRaises(ValueError):
            fixture.configure(settle_seconds=60,bucket_end_queries={'availability':'changed_meta'})


if __name__ == '__main__':
    unittest.main()
