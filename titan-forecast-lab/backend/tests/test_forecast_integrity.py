import numpy as np
import pandas as pd
import pytest
from app.forecast import BaselineModel,ForecastEngine,PurgedKFold,HoldoutVault

def sample():
    return pd.DataFrame({'close':np.linspace(100,120,200)})

def test_probs():
    p=BaselineModel().predict_proba(sample())
    assert np.isclose(sum(p),1)
    assert all(0<=x<=1 for x in p)

def test_receipt_not_verified():
    r=ForecastEngine(BaselineModel(),HoldoutVault()).predict(sample(),'TEST')
    assert r.receipt_id.startswith('fc-TEST-5-')
    assert r.verified is False

def test_holdout_single_use():
    v=HoldoutVault(); assert v.try_access('a')
    with pytest.raises(RuntimeError): v.try_access('b')

def test_purge_gap():
    for train,test in PurgedKFold(n_splits=3,purge_gap=5).split(60):
        assert max(train)+5 < min(test)

def test_bad_horizon():
    with pytest.raises(ValueError): BaselineModel().predict_proba(sample(),0)
