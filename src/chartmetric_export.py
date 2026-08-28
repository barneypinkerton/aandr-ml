import csv


def parse_export(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return [
            {
                "artist": row["Artist"],
                "country": row.get("Country", ""),
                "genres": [g.strip() for g in row.get("Genres", "").split(",") if g.strip()],
                "career_stage": row.get("Career Stage", ""),
                "recent_momentum": row.get("Recent Momentum", ""),
                "consistent_growth": row.get("Consistent Growth", ""),
                "synchronous_growth": row.get("Synchronous Growth", ""),
                "user_engagement": row.get("User Engagement", ""),
                "user_curation": row.get("User Curation", ""),
                "editorial_curation": row.get("Editorial Curation", ""),
                "trigger_cities": row.get("Trigger Cities", ""),
                "international_development": row.get("International Development", ""),
            }
            for row in reader
            if row.get("Artist")
        ]


if __name__ == "__main__":
    import json
    import sys

    artists = parse_export(sys.argv[1])
    print(json.dumps(artists[:3], indent=2))
    print(f"\n{len(artists)} artists parsed", file=sys.stderr)
