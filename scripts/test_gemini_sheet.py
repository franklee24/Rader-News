"""Transport tests use synthetic fixtures only. Never publish a fixture."""
import csv
import json
import tempfile
import unittest
from gemini_checkpoint import audit
from pathlib import Path

import apply_chatgpt_review as importer
from gemini_sheet import export, freshness, restore, check_quality, signature


class TestSheet(unittest.TestCase):
    def setUp(self):
        self.when = '2026-12-18 09:18'
        self.items = [dict(id=f'sample-{i}',title='Original headline '+str(i),summary='test, 中文',
                           source='test',url='https://example.org',published_at='2026-12-17T23:00:00Z',
                           country='中国',tier='tier1',section='tier1',category='') for i in range(25)]
        digest = importer.batch_id_for([x['id'] for x in self.items])
        self.pack = dict(schema_version=2, batch_id=digest,candidate_count=25,
                         generated_beijing=self.when, items=self.items)
        self.reply = dict(schema_version=3,batch_id=digest,candidate_count=25,sheet=signature(self.pack),
                          rows=[[n,'keep',60,0.8,'测试','测试标题'+str(n),'测试筛选'+str(n),
                                 '测试评分'+str(n),'event'+str(n),[]] for n in range(25,0,-1)])

    def test_export_and_reverse_order(self):
        with tempfile.TemporaryDirectory() as directory:
            export(self.pack,Path(directory))
            with (Path(directory)/'gemini_review_input.csv').open(encoding='utf-8-sig') as f:
                rows=list(csv.DictReader(f))
            self.assertEqual([x['id'] for x in rows],[x['id'] for x in self.items])
            self.assertIn(self.reply['sheet'],(Path(directory)/'gemini_review_prompt.md').read_text())
        result = restore(self.reply,self.pack)
        check_quality(result['items'],self.when,self.pack)
        self.assertEqual(importer.validate(result)[0]['title_zh'],'测试标题1')

    def test_invalid_coverage_and_wrong_input(self):
        for bad in (self.reply['rows'][:-1],self.reply['rows'][:-1]+[self.reply['rows'][0]],
                    [[True]+self.reply['rows'][0][1:]]+self.reply['rows'][1:]):
            with self.assertRaises(SystemExit):
                restore(dict(self.reply,rows=bad),self.pack)
        self.items[1]['source']='changed'
        with self.assertRaises(SystemExit):
            restore(self.reply,self.pack)

    def test_template_mixed_translation_and_tampering(self):
        for k,v in [('reason_zh','通用理由'),('title_zh','特朗普 to stop the proposed legislation'),
                    ('score',True),('title','different'),('facts_to_verify','not an array')]:
            data=restore(self.reply,self.pack)['items']
            for x in data:
                x[k]=v
            with self.assertRaises(SystemExit):
                check_quality(data,self.when,self.pack)

    def test_news_windows(self):
        row=self.items[0]
        for value in ['', 'not a date','2026-12-18T12:00:00Z','2022-12-13T00:00:00Z']:
            self.assertNotEqual(freshness(dict(row,published_at=value),self.when),'eligible')
        old=dict(row,published_at='2026-12-16T01:18:00Z')
        self.assertEqual(freshness(old,self.when),'expired')
        self.assertEqual(freshness(dict(old,section='_ai_candidates'),self.when),'eligible')
        self.assertEqual(freshness(dict(old,title='某省原副省长接受审查调查'),self.when),'eligible')
        self.assertEqual(freshness(dict(old,section='_ai_candidates',published_at='2026-12-10T12:00:00Z'),self.when),'expired')

    def test_no_partial_publication(self):
        first=dict(self.reply,rows=self.reply['rows'][:11])
        second=dict(self.reply,rows=self.reply['rows'][11:])
        report,merged=audit(self.pack,[first])
        self.assertIsNone(merged)
        self.assertEqual(report['missing'],'1-14')
        report,merged=audit(self.pack,[first,self.reply])
        self.assertEqual(len(merged['rows']),25)
        self.assertEqual(audit(self.pack,[first,second])[1],merged)
        changed=list(first['rows'][0])
        changed[2]=99
        with self.assertRaises(SystemExit):
            audit(self.pack,[first,dict(first,rows=[changed])])
        changed[1]='unknown'
        report,merged=audit(self.pack,[dict(first,rows=[changed])])
        self.assertIsNone(merged)
        self.assertEqual(report['invalid_count'],1)

    def test_invalid_and_inactive_A(self):
        with tempfile.TemporaryDirectory() as path:
            file=Path(path)/'a.json'
            for status in ['partial','active']:
                file.write_text(json.dumps(dict(status=status,batch_id=self.pack['batch_id'],items=[])))
                c=importer.make_comparison(file,dict(self.pack,status='active'))
                self.assertEqual(c['status'],'a_not_active')
                self.assertEqual(c['matched_count'],0)


if __name__ == '__main__':
    unittest.main()
