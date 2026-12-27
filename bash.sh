git ls-remote https://github.com/auraecosystem/smart-farming-app.git
gh repo view auraecosystem/smart-farming-app --json name,isPrivate,defaultBranchRef,primaryLanguage,pushedAt
git clone --depth=1 https://github.com/auraecosystem/smart-farming-app.git
cd smart-farming-app && find . -maxdepth 3 -not -path '*/.*'
python -c "import lora_sms_codec as c; f = c.pack_frame(node_hash32=0x12345678, seq_no=9, epoch_s=1766808000, metric_id=1, value=34.2); assert c.unpack_frame(f)['seq_no'] == 9"
psql "$DATABASE_URL" -c "SELECT hypertable_name, num_chunks FROM timescaledb_information.hypertables WHERE hypertable_name = 'telemetry_readings';"
PYTHONPATH=. python fuzz_telemetry_harness.py --seed 20261227 --iterations 500
PYTHONPATH=. pytest -q test_fuzz_telemetry.py
