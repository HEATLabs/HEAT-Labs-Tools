import pandas as pd
import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional

# Configs
EXCEL_FOLDER = "../../HEAT-Labs-Configs/cf-export"
JSON_OUTPUT_PATH = "../../HEAT-Labs-Configs/cf-data.json"
START_YEAR = 2025
BYTES_TO_GB = 1_000_000_000
MONTH_MAP = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}


class DataAggregator:
    def __init__(self, excel_folder: str, json_path: str, start_year: int = START_YEAR):
        self.excel_folder = Path(excel_folder)
        self.json_path = Path(json_path)
        self.start_year = start_year
        self.required_files = [
            "total_data_served.csv",
            "total_requests.csv",
            "unique_visitors.csv",
            "data_cached.csv",
        ]

    # Date parsing
    def parse_day_month(self, day_str: str):
        """Split '9 NOV' -> (9, 11). No year information here."""
        day_num, month_abbr = day_str.strip().split()
        month_num = MONTH_MAP.get(month_abbr.upper())
        if month_num is None:
            raise ValueError(f"Invalid month abbreviation: {month_abbr!r}")
        return int(day_num), month_num

    def resolve_dates(
        self, day_month_pairs: List[tuple], anchor: Optional[datetime]
    ) -> List[datetime]:
        resolved: List[datetime] = []
        prev: Optional[datetime] = anchor

        for day_num, month_num in day_month_pairs:
            if prev is None:
                # Very first date ever seen.
                year = self.start_year
            else:
                year = prev.year
                candidate = datetime(year, month_num, day_num)
                if candidate < prev.replace(hour=0, minute=0, second=0, microsecond=0):
                    if month_num < prev.month:
                        year += 1

            resolved.append(datetime(year, month_num, day_num))
            prev = resolved[-1]

        return resolved

    # CSV ingestion
    def read_csv_files(self, anchor: Optional[datetime]) -> pd.DataFrame:
        visitors_path = self.excel_folder / "unique_visitors.csv"
        if not visitors_path.exists():
            raise FileNotFoundError(
                f"unique_visitors.csv not found in {self.excel_folder}"
            )

        # unique_visitors is the base / anchor frame.
        df_visitors = pd.read_csv(visitors_path)
        df_visitors.rename(columns={"value": "unique_visitors"}, inplace=True)
        pairs = [self.parse_day_month(s) for s in df_visitors["timestamp"]]
        df_visitors["datetime"] = self.resolve_dates(pairs, anchor)
        df_visitors["date_iso"] = df_visitors["datetime"].dt.strftime("%Y-%m-%d")
        base_df = df_visitors[["date_iso", "unique_visitors"]].copy()

        other_files = {
            "total_data_served.csv": "total_data_served",
            "total_requests.csv": "total_requests",
            "data_cached.csv": "data_cached",
        }

        for filename, column in other_files.items():
            path = self.excel_folder / filename
            if not path.exists():
                continue
            df = pd.read_csv(path)
            df.rename(columns={"value": column}, inplace=True)
            pairs = [self.parse_day_month(s) for s in df["timestamp"]]
            df["datetime"] = self.resolve_dates(pairs, anchor)
            df["date_iso"] = df["datetime"].dt.strftime("%Y-%m-%d")
            base_df = pd.merge(
                base_df, df[["date_iso", column]], on="date_iso", how="outer"
            )

        base_df = base_df.sort_values("date_iso").reset_index(drop=True)

        for col in [
            "total_data_served",
            "total_requests",
            "data_cached",
            "unique_visitors",
        ]:
            if col in base_df.columns:
                base_df[col] = base_df[col].fillna(0).astype("int64")

        return base_df

    def load_existing_json(self) -> Dict[str, Any]:
        if not self.json_path.exists():
            initial_data = {
                "metadata": {"last_updated": None, "total_days": 0},
                "daily_data": [],
                "totals": {
                    "all_time": {
                        "data_served_gb": 0,
                        "data_cached_gb": 0,
                        "total_requests": 0,
                        "total_visitors": 0,
                    },
                    "monthly": {},
                },
            }
            return initial_data

        with open(self.json_path, "r") as f:
            return json.load(f)

    def get_latest_date_in_json(self, json_data: Dict[str, Any]) -> Optional[datetime]:
        if not json_data.get("daily_data"):
            return None
        return max(
            datetime.fromisoformat(item["date_iso"]) for item in json_data["daily_data"]
        )

    def convert_df_to_records(self, df: pd.DataFrame) -> List[Dict[str, Any]]:
        return [
            {
                "date_iso": row["date_iso"],
                "total_data_served": int(row.get("total_data_served", 0)),
                "data_cached": int(row.get("data_cached", 0)),
                "total_requests": int(row.get("total_requests", 0)),
                "unique_visitors": int(row.get("unique_visitors", 0)),
            }
            for _, row in df.iterrows()
        ]

    # Calculate totals and monthly summaries
    def calculate_totals(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        # Initialize totals
        total_data_served = 0
        total_data_cached = 0
        total_requests = 0
        total_visitors = 0

        # Initialize monthly totals
        monthly_totals: Dict[str, Dict[str, int]] = {}

        for record in records:
            total_data_served += record["total_data_served"]
            total_data_cached += record["data_cached"]
            total_requests += record["total_requests"]
            total_visitors += record["unique_visitors"]

            # Extract month from date
            month_key = record["date_iso"][:7]
            bucket = monthly_totals.setdefault(
                month_key,
                {"data_served": 0, "data_cached": 0, "requests": 0, "visitors": 0},
            )
            bucket["data_served"] += record["total_data_served"]
            bucket["data_cached"] += record["data_cached"]
            bucket["requests"] += record["total_requests"]
            bucket["visitors"] += record["unique_visitors"]

        return {
            "all_time": {
                "data_served_gb": round(total_data_served / BYTES_TO_GB, 2),
                "data_cached_gb": round(total_data_cached / BYTES_TO_GB, 2),
                "total_requests": total_requests,
                "total_visitors": total_visitors,
            },
            "monthly": {
                month: {
                    "data_served_gb": round(d["data_served"] / BYTES_TO_GB, 2),
                    "data_cached_gb": round(d["data_cached"] / BYTES_TO_GB, 2),
                    "requests": d["requests"],
                    "visitors": d["visitors"],
                }
                for month, d in sorted(monthly_totals.items())
            },
        }

    def update_json_data(
        self, new_records: List[Dict[str, Any]], existing_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        existing_records = existing_data.get("daily_data", [])
        by_date = {r["date_iso"]: r for r in existing_records}

        added = 0
        for record in new_records:
            date_iso = record["date_iso"]
            if date_iso in by_date:
                if by_date[date_iso] != record:
                    by_date[date_iso] = record
            else:
                by_date[date_iso] = record
                added += 1

        all_records = [by_date[d] for d in sorted(by_date.keys())]
        totals = self.calculate_totals(all_records)

        metadata = existing_data.get("metadata", {})
        metadata["last_updated"] = datetime.now().isoformat()
        metadata["total_days"] = len(all_records)
        if all_records:
            metadata["date_range"] = {
                "start": all_records[0]["date_iso"],
                "end": all_records[-1]["date_iso"],
            }

        return {
            "metadata": metadata,
            "daily_data": all_records,
            "totals": totals,
            "_added": added,
        }

    def save_json(self, data: Dict[str, Any]) -> None:
        self.json_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {k: v for k, v in data.items() if not k.startswith("_")}
        with open(self.json_path, "w") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)

    def process(self) -> Dict[str, Any]:
        # Load existing JSON data
        existing_data = self.load_existing_json()
        existing_days = len(existing_data.get("daily_data", []))
        anchor = self.get_latest_date_in_json(existing_data)

        # Read and process CSV files
        try:
            df = self.read_csv_files(anchor)
            new_records = self.convert_df_to_records(df)

            # Update with existing data
            updated_data = self.update_json_data(new_records, existing_data)

            # Get counts
            added = updated_data.pop("_added", 0)
            total_days = len(updated_data.get("daily_data", []))

            print(f"Days in JSON before: {existing_days}")
            print(f"New days added:      {added}")
            print(f"Total days now:      {total_days}")
            if updated_data["metadata"].get("date_range"):
                print(f"Date range:          {updated_data['metadata']['date_range']}")

            # Save to JSON
            self.save_json(updated_data)

            return updated_data

        except Exception as e:
            print(f"Error processing data: {e}")
            import traceback

            traceback.print_exc()
            return existing_data


def main():
    # Initialize the aggregator
    aggregator = DataAggregator(
        excel_folder=EXCEL_FOLDER,
        json_path=JSON_OUTPUT_PATH,
        start_year=START_YEAR,
    )

    # Process the data
    aggregator.process()


if __name__ == "__main__":
    main()
