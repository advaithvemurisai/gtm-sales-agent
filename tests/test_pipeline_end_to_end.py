import pytest

from backend.agent.pipeline import run_evaluation_pipeline
from backend.agent.verdict import format_verdict_display


@pytest.fixture(autouse=True)
def set_env_vars(monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'test-key')


def test_run_evaluation_pipeline_and_format_verdict(monkeypatch):
    from backend.agent import evidence_cache
    evidence_cache.clear()
    """Run the pipeline with mocked research tools and mocked LLM steps."""
    monkeypatch.setattr('backend.agent.pipeline.get_tech_signals', lambda company_name, company_website=None: {
        'raw_data': {'company_name': company_name, 'technologies': {'other': ['ERP']}},
        'summary': 'Technology summary placeholder.',
    })

    monkeypatch.setattr('backend.agent.pipeline.get_hiring_signals', lambda company_name, company_website=None: {
        'raw_data': {'company_name': company_name, 'open_positions': ['Operations']},
        'summary': 'Hiring summary placeholder.',
    })

    monkeypatch.setattr('backend.agent.pipeline.get_web_search_data', lambda company_name, company_website=None: {
        'raw_data': {
            'fundamentals': f'{company_name} raised a seed round.',
            'news': 'Recent market update.',
            'company_signals': {
                'funding_stage': 'Seed',
                'headcount_range': '50-100',
                'founded_year': '2019',
                'headquarters': 'Austin, TX',
                'revenue_estimate': '$5M-$10M',
            },
        },
        'summary': 'Web search summary placeholder.',
    })

    monkeypatch.setattr('backend.agent.pipeline.detect_flags', lambda *args, **kwargs: [])
    monkeypatch.setattr('backend.agent.pipeline.write_narrative', lambda **kwargs: {
        'reasoning': 'Funding stage and company size are outside the target profile.',
        'signals': [
            {'text': 'Funding stage mismatch (web search / fundamentals)', 'source_ids': []},
            {'text': 'Company size below the target range', 'source_ids': []},
        ],
        'next_step': 'Revisit after a Series A.',
    })

    result = run_evaluation_pipeline(
        company_name='Test Company',
        icp_profile={
            'target_company_size': '100-1000',
            'funding_stage': ['Series A'],
            'tech_signals': ['ERP'],
            'hiring_signals': ['Operations'],
            'budget_indicator': 'mid-market',
            'raw_description': 'B2B logistics intelligence platform',
        }
    )

    assert result['company_name'] == 'Test Company'
    assert result['verdict']['narrative_source'] == 'llm'
    assert result['verdict']['decision'] == 'DEPRIORITIZE'
    # Seed and 50-100 people miss both the funding stage and the 100-1000 size target.
    assert result['verdict']['decision_rule'].startswith('Deprioritize: both company size and funding stage')

    formatted = format_verdict_display(result['verdict'])
    assert formatted['decision'] == 'DEPRIORITIZE'
    assert formatted['signals'][0]['text'] == 'Funding stage mismatch (web search / fundamentals)'
