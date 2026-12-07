INSERT INTO app.institutions (id, code, name, institution_type, color)
VALUES (gen_random_uuid(), 'MUTHOOT', 'Muthoot Finance Limited', 'NBFC', '#b91c1c')
ON CONFLICT (code) DO NOTHING;
