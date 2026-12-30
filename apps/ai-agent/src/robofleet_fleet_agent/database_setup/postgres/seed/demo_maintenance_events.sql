-- FICTIONAL demo data for the fleet agent's maintenance-history tool (applied by postgres/setup_postgres.py).
--
-- Role in the architecture: gives the SQL tool something to read in the demo. Every row is
-- invented for the simulated robots rbt-sim-amr-0001..0005 and flagged demo_data = true; the
-- technician names are placeholders ("Demo Tech A"...). Idempotent: ON CONFLICT DO NOTHING.

INSERT INTO fleet_agent.maintenance_event
    (robot_id, occurred_at, kind, summary, performed_by, demo_data)
VALUES
    ('rbt-sim-amr-0001', '2026-11-02T09:15:00Z', 'inspection',
     'Fictional demo record: routine 500-hour inspection, no findings.', 'Demo Tech A', true),
    ('rbt-sim-amr-0001', '2026-12-01T14:00:00Z', 'firmware_update',
     'Fictional demo record: drive controller firmware updated to sim 1.4.2.', 'Demo Tech B', true),
    ('rbt-sim-amr-0002', '2026-10-20T08:30:00Z', 'battery_replacement',
     'Fictional demo record: battery pack replaced after capacity test below 80 %.', 'Demo Tech A', true),
    ('rbt-sim-amr-0002', '2026-11-18T10:45:00Z', 'calibration',
     'Fictional demo record: lidar and wheel odometry recalibrated.', 'Demo Tech C', true),
    ('rbt-sim-amr-0002', '2026-12-05T16:20:00Z', 'inspection',
     'Fictional demo record: post-replacement battery check, nominal.', 'Demo Tech B', true),
    ('rbt-sim-amr-0003', '2026-11-25T11:00:00Z', 'motor_service',
     'Fictional demo record: left wheel motor bearing replaced (noise reported).', 'Demo Tech C', true),
    ('rbt-sim-amr-0004', '2026-09-30T13:10:00Z', 'repair',
     'Fictional demo record: bumper sensor cable reconnected.', 'Demo Tech A', true),
    ('rbt-sim-amr-0004', '2026-12-08T09:00:00Z', 'inspection',
     'Fictional demo record: charging contacts cleaned, battery health 74 %.', 'Demo Tech B', true),
    ('rbt-sim-amr-0005', '2026-11-10T15:30:00Z', 'calibration',
     'Fictional demo record: temperature sensor offset corrected by -0.5 C.', 'Demo Tech C', true)
ON CONFLICT (robot_id, occurred_at, kind) DO NOTHING;
