from pathlib import Path

from buildflow.residential_baseline import predict_dice as predict
from buildflow.residential_network import network, source_edges
from buildflow.residential_view import selected_projects


def activity(i, name, days, pred=''):
    return dict(id=i,name=name,duration=days,predecessors=pred,summary=False)


def test_typed_constraints_and_ambiguous_reference():
    rows = [activity('1','Wall',5), activity('2','Wall',2,'1SS+2 days'),
            activity('3','Cure',3,'1FF+4 days')]
    edges, issues = source_edges(rows)
    assert not issues
    g = network(rows,edges)
    assert g['nodes']['2']['es'] == 2
    assert g['nodes']['3']['es'] == 6 and g['nodes']['3']['critical']
    rows[2].update(predecessors='Wall',relation='FS')
    edges, issues = source_edges(rows)
    assert issues and len(edges) == 1


def test_pools_and_evidence_transfer(tmp_path):
    assert len(selected_projects('india')) == 5 and len(selected_projects('mixed')) == 12
    source = Path(__file__).parents[1] / 'datasets'
    if not (source/'paired_boq_and_schedules').exists():
        import pytest
        pytest.skip('local residential corpus unavailable')
    boq = ('Description,Quantity,Unit\nEarthwork excavation in foundation,60,cum\n'
           'Foundation masonry / C.C. bed (1:4:8) and trapezoidal RCC footing,22,cum\n').encode()
    result = predict(boq,'sample.csv',source,'india')
    assert result['matched']==2 and 'A1020 → A1030' in result['edges'][0]['evidence']
    assert result['graph']['nodes']['B2']['es']==3
    unresolved = predict(b'Description,Quantity,Unit\nQzx unmatched,1,no\n','x.csv',source,'mixed')
    assert unresolved['matched']==0 and not unresolved['graph']['solved']
