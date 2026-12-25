import copy
import unittest
from mrs_format import plan, notice, author_notice

class MRSTests(unittest.TestCase):
 def test_mixed_category_keeps_full_and_suffix_only(self):
  raw={'full':{'cdn.example'},'suffix':{'example.org'},'regex':{'^r[0-9]+\\.example$'},'keyword':{'brand'}}
  before=copy.deepcopy(raw)
  lines,mode,info=plan('geosite',raw)
  self.assertEqual(lines,['+.example.org','cdn.example'])
  self.assertEqual(mode,'domain')
  self.assertEqual(info,{'partial':True,'included':2,'excluded':{'regex':1,'keyword':1}})
  self.assertEqual(raw,before)
  self.assertIn('регулярные выражения',notice(info))
  self.assertIn('ключевые слова',notice(info))
 def test_only_unsupported_has_no_file(self):
  lines,_,info=plan('geosite',{'regex':{'^example$'}})
  self.assertEqual(lines,[])
  self.assertEqual(info['included'],0)
 def test_ordinary_domains_and_ips_stay_full(self):
  lines,_,info=plan('geosite',{'suffix':{'example.org'}})
  self.assertFalse(info['partial'])
  self.assertEqual(notice(info),'')
  lines,mode,info=plan('geoip',{'cidr':{'192.0.2.1/24','192.0.2.0/24'}})
  self.assertEqual(lines,['192.0.2.0/24'])
  self.assertEqual(mode,'ipcidr')
  self.assertFalse(info['partial'])
 def test_invalid_plain_domains_are_reported(self):
  lines,_,info=plan('geosite',{'full':{'valid.example','invalid /name'}})
  self.assertEqual(lines,['valid.example'])
  self.assertEqual(info['excluded'],{'invalid_domains':1})
 def test_author_transform_is_described(self):
  note=author_notice({'regex':{'^example$'},'keyword':{'brand'}})
  self.assertIn('пропущены — 1',note)
  self.assertIn('преобразованы автором',note)

if __name__=='__main__':unittest.main()
