import pandas as pd
import pytest
from app import market_analysis as ma


@pytest.mark.parametrize('price,zone,percent', [(2400,'equilibrium',50.), (2380,'discount',0.), (2420,'premium',100.), (2430,'premium',125.), (2370,'discount',-25.), (2392,'equilibrium',30.), (2408,'equilibrium',70.)])
def test_zone(price, zone, percent):
    result = ma.get_premium_discount_zone(2420, 2380, price)
    assert (result['zone'], result['percent']) == (zone, percent)


def test_invalid_range():
    z = ma.get_premium_discount_zone(2400, 2400, 2400)
    assert z['invalid_range'] and z['percent'] is None and z['zone'] == 'equilibrium'


@pytest.mark.parametrize('price,bias,direction,new_range', [(2370,'bullish','down',(2420,2360)), (2430,'bearish','up',(2440,2380))])
def test_break_survives_recalculation_and_blocks(price, bias, direction, new_range):
    previous = ma.get_premium_discount_zone(2420,2380,2388 if direction == 'down' else 2415)
    h1 = ma._zone_with_structure(*new_range,price,'H1',previous)
    assert h1['structure_broken'] and h1['break_direction'] == direction
    assert 0 < h1['percent'] < 100
    fields = ma._zone_verdict_fields({'H1':h1,'H4':ma._zone_with_structure(2500,2300,price,'H4')},bias,price)
    assert fields['zone_invalidated']
    prompt = ma._build_ai_prompt(fields)
    assert 'слом структуры' in prompt and direction in prompt and 'zone_invalidated' in prompt


def test_h4_break_only_warns():
    zones = {'H1':ma._zone_with_structure(2500,2300,2370,'H1'), 'H4':ma._zone_with_structure(2420,2380,2370,'H4')}
    fields = ma._zone_verdict_fields(zones,'bullish',2370)
    assert fields['structure_broken'] and not fields['zone_invalidated']


def test_extreme_requires_matching_ob_at_price():
    zones = {tf:ma._zone_with_structure(2420,2380,2418,tf) for tf in ('H1','H4')}
    assert len(ma._zone_verdict_fields(zones,'bullish',2418)['zone_warnings']) == 2
    assert len(ma._zone_verdict_fields(zones,'bullish',2418,'2410-2420')['zone_warnings']) == 1


def test_build_integration(monkeypatch):
    frame = pd.DataFrame({'Open':[2400.]*60,'High':[2420.]*60,'Low':[2380.]*60,'Close':[2370.]*60})
    monkeypatch.setattr(ma,'_download_ohlc',lambda *a,**k:(frame,'test'))
    monkeypatch.setattr(ma,'_alignment_score',lambda *a:(4,4,'bullish','aligned'))
    monkeypatch.setattr(ma,'_news_risk_block',lambda:'')
    monkeypatch.setattr(ma,'_ai_summarize',lambda data,fallback:ma._build_ai_prompt(data))
    monkeypatch.setattr(ma,'_previous_zones',{})
    result = ma.build_market_analysis()
    assert result['zone_invalidated'] and result['structure_broken']
    assert 'Better to Wait' in result['verdict_label']
    assert 'слом структуры' in result['ai_summary']
    assert set(result['premium_discount_zones']) == {'H1','H4'}


def test_refresh_uses_each_timeframe_and_previous_bounds(monkeypatch):
    h1 = pd.DataFrame({'High':[2420.]*6, 'Low':[2380.]*6})
    h4 = pd.DataFrame({'High':[2500.]*6, 'Low':[2300.]*6})
    monkeypatch.setattr(ma,'_previous_zones',{})
    first = ma._calculate_zones(h1,h4,2388,('test','test'))
    assert not first['H1']['structure_broken']
    h1.loc[5,'Low'] = 2360
    second = ma._calculate_zones(h1,h4,2370,('test','test'))
    assert second['H1']['swing_low'] == 2360
    assert second['H1']['broken_level'] == 2380
    assert second['H1']['structure_broken']
    assert second['H4']['swing_low'] == 2300
    assert not second['H4']['structure_broken']


def test_missing_h1_does_not_substitute_h4(monkeypatch):
    monkeypatch.setattr(ma,'_previous_zones',{})
    h4 = pd.DataFrame({'High':[2500.]*6, 'Low':[2300.]*6})
    zones = ma._calculate_zones(pd.DataFrame(),h4,2400,('test','test'))
    assert zones['H1']['invalid_range'] and zones['H1']['percent'] is None
    assert zones['H4']['percent'] == 50
