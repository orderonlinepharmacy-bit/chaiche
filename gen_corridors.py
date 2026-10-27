# -*- coding: utf-8 -*-
"""生成 corridors/*.json：按站名解析电报码，缺码的站会报出来。"""
import json, os, sys

BASE = os.path.dirname(os.path.abspath(__file__))
n2c = json.load(open(os.path.join(BASE, 'data', 'stations.json'), encoding='utf-8'))

# (站名, 里程)；里程为 None 表示估算/未知
JINGHU = [
    ('上海虹桥', 0), ('昆山南', 50), ('苏州北', 81), ('无锡东', 117),
    ('常州北', 166), ('丹阳北', 191), ('镇江南', 226), ('南京南', 295),
    ('滁州', 352), ('定远', 421), ('蚌埠南', 469), ('宿州东', 579),
    ('徐州东', 630), ('枣庄', 689), ('滕州东', 722), ('曲阜东', 801),
    ('泰安', 856), ('济南西', 918), ('德州东', 1018), ('沧州西', 1098),
    ('天津南', 1187), ('廊坊', 1258), ('北京南', 1318),
]

JINGHA = [
    ('北京朝阳', 0), ('顺义西', 24), ('怀柔南', 54), ('密云', 73),
    ('兴隆县西', 93), ('安匠', 112), ('承德南', 192), ('承德县北', 216),
    ('平泉北', 256), ('牛河梁', 300), ('喀左', 334), ('奈林皋', 366),
    ('辽宁朝阳', 395), ('北票', 421), ('乌兰木图', 452), ('阜新', 478),
    ('黑山北', 520), ('新民北', 575), ('沈阳西', 672), ('沈阳北', 697),
    ('铁岭西', 741), ('开原西', 776), ('昌图西', 815), ('四平东', 861),
    ('公主岭南', 918), ('长春西', 995), ('德惠西', 1044), ('扶余北', 1088),
    ('双城北', 1140), ('哈尔滨西', 1235),
]

NANGUANG = [
    ('广州南', 0), ('佛山西', 33), ('三水南', 51), ('肇庆东', 76),
    ('云浮东', 138), ('南江口', 176), ('郁南', 215), ('梧州南', 246),
    ('藤县', 271), ('平南南', 330), ('桂平', 365), ('贵港', 423),
    ('宾阳', 480), ('南宁东', 563),
]

# extra_probes = 从支线汇入主廊道的 OD 对，用来兜住「半路汇入」的车
SPECS = [
    ('jinghu', '京沪高铁', JINGHU,
     {'name': '京沪高铁',
      'km_note': '上海虹桥为 0，全线 1318 km，已核对',
      'extra_probes': [
          ('ENH', 'NKH'),   # 合肥南→南京南（合宁汇入）
          ('ZAF', 'UUH'),   # 郑州东→徐州东（郑徐汇入）
          ('QHK', 'JGK'),   # 青岛北→济南西（济青汇入）
          ('HGH', 'NKH'),   # 杭州东→南京南（宁杭汇入）
          ('TXP', 'TIP'),   # 天津西→天津南（津秦汇入）
      ]}),
    ('jingha', '京哈高铁', JINGHA,
     {'name': '京哈高铁',
      'km_note': '北京朝阳为 0；锚点里程（承德南192/沈阳北697/长春西995/哈尔滨西1235）可靠，其余为估算',
      'extra_probes': [
          ('TLD', 'SYT'),   # 通辽→沈阳
          ('DUT', 'SYT'),   # 丹东→沈阳
          ('DFT', 'SYT'),   # 大连北→沈阳
          ('SYT', 'CRT'),   # 沈阳→长春西（经沈阳北或直上）
      ]}),
    ('nanguang', '南广铁路', NANGUANG,
     {'name': '南广铁路',
      'km_note': '广州南为 0，全线 563 km，已核对',
      'extra_probes': [
          ('KOM', 'NFZ'),   # 昆明南→南宁东（南昆汇入）
          ('LZZ', 'NFZ'),   # 柳州→南宁东（柳南汇入）
          ('BHZ', 'NFZ'),   # 北海→南宁东（南防汇入）
          ('ZHQ', 'IZQ'),   # 珠海→广州南（广珠汇入）
      ]}),
]

os.makedirs(os.path.join(BASE, 'corridors'), exist_ok=True)
bad = []
for key, label, rows, meta in SPECS:
    stations = []
    for nm, km in rows:
        code = n2c.get(nm)
        if not code:
            bad.append((key, nm))
        stations.append({'name': nm, 'code': code, 'km': km})
    out = {'name': meta['name'], 'km_note': meta['km_note'],
           'extra_probes': meta['extra_probes'], 'stations': stations}
    p = os.path.join(BASE, 'corridors', key + '.json')
    with open(p, 'w', encoding='utf-8') as fp:
        json.dump(out, fp, ensure_ascii=False, indent=1)
    print('%-11s %2d 站 -> %s' % (key, len(stations), p))

if bad:
    print('\n!! 未解析到电报码：')
    for k, nm in bad:
        print('   ', k, nm)
else:
    print('\n全部站名已解析')
