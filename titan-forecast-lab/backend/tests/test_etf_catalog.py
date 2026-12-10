from app.data.etf_catalog import SAUDI_ETFS,list_all_etfs

def test_catalog():
    assert len(SAUDI_ETFS)==13
    assert len({e.symbol for e in SAUDI_ETFS})==13
    assert all(not e.verified for e in SAUDI_ETFS)
    assert len(list_all_etfs(include_us=False))==13
