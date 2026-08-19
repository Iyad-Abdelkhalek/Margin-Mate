"""Populate Margin Mate with realistic demo data.  Usage:  python seed_demo.py"""
import database

if __name__ == "__main__":
    database.init_db()
    counts = database.load_demo_data()
    print("Seeded demo data:", counts)
