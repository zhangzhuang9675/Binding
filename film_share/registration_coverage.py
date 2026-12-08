"""Compare exact programme parts with file-verified complete editions of the same issue."""


def covered_item(item, observation):
    season, unit, number, part = item
    return (item in observation['items'] or
            (bool(part) and unit == '期' and (season, unit, number, '') in observation.get('full', ())))


def common_items(observations):
    observations = list(observations)
    if not observations:
        return set()
    named = set.union(*(obs['items'] for obs in observations))
    return {item for item in named if all(covered_item(item, obs) for obs in observations)}
