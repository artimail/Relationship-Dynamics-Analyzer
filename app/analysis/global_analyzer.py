from .period_analyzer import analyze as analyze_period

def analyze(repo, spec, config, client):
    return analyze_period(repo, spec, config, client, kind='global')
