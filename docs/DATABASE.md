# Database Handling

The release intentionally does not include the previous `server/app.db` test database.

The old database contained historical demonstration measurements produced under an earlier fault-classification state. Those records are not valid V2.4 validation data and should not be used in the research paper as V2.4 results.

On the first server start, `server/app.py` automatically creates `server/app.db` and seeds the prototype user accounts.

For research experiments:

1. Start with the clean database.
2. Record the V2.4 firmware version and calibration values.
3. Run the complete test plan.
4. Export the resulting CSV.
5. Preserve the exported dataset with the corresponding firmware version and test conditions.
