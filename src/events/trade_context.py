"""Point-in-time event features joined by canonical identity, never ticker."""
import math


def context(events, canonical_asset_id, direction, decision_ms):
    selected = []
    signed = []
    direction_map = {"up": 1, "down": -1, "positive": 1, "negative": -1,
                     "bullish": 1, "bearish": -1}
    for event in events:
        received = int(event.get("latest_received_at_ms") or 0)
        published = int(event.get("first_published_at_ms") or 0)
        if not 0 < published <= received <= decision_ms or decision_ms-published > 86_400_000:
            continue
        links = [link for link in event.get("impacted_assets", [])
                 if link.get("canonical_asset_id") == canonical_asset_id]
        if not canonical_asset_id or not links:
            continue
        credible = float(event.get("credibility") or 0)
        novelty = float(event.get("novelty") or 0)
        half_life = float(event.get("decay_half_life_minutes") or 120)
        if not all(math.isfinite(v) for v in (credible, novelty, half_life)):
            continue
        trusted = (credible >= .7 and not event.get("authenticity_risk")
                   and event.get("contradiction_state") == "none" and event.get("event_type") != "RUMOR")
        sign = direction_map.get(str(links[0].get("expected_direction",
                                event.get("expected_direction", ""))).lower(), 0)
        age = (decision_ms-published)/60_000
        weight = max(0, min(1, credible))*max(0, min(1, novelty))*2**(-age/max(1, half_life))
        if trusted:
            signed.append(sign*weight)
        selected.append(dict(event_id=str(event["event_id"]),event_type=event.get("event_type"),
            summary=str(event.get("summary") or "")[:800],published_at_ms=published,
            received_at_ms=received,credible=trusted,direction=sign,
            evidence_urls=list(event.get("evidence_urls") or [])[:3],weight=weight))
    score = sum(signed)*(1 if direction == "LONG" else -1)
    return dict(events=selected[:10],event_count=len(selected),trusted_count=len(signed),
                directional_score=score,event_filter_pass=score >= -.25,
                policy_version="event-context-v1",canonical_asset_id=canonical_asset_id)
