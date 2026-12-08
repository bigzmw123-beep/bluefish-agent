"""Relevance screening is not an answerability or factuality guarantee."""
DEFAULT_MIN_SIMILARITY = 0.65

def screen(rows, minimum=DEFAULT_MIN_SIMILARITY):
    if not 0<=minimum<=1:raise ValueError('Similarity threshold must be in [0, 1]')
    return [row for row in rows if float(row.get('similarity',-1))>=minimum]
