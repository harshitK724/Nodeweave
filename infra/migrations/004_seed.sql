-- Placeholder prices so cost math works in dev. Replace with current list prices
-- from each provider's pricing page before relying on the numbers (D3).
INSERT INTO model_prices (provider, model, input_per_mtok, output_per_mtok) VALUES
  ('mock',      'mock-1',        0.000000, 0.000000),
  ('anthropic', 'claude-sonnet', 3.000000, 15.000000),
  ('openai',    'gpt-4o-mini',   0.150000, 0.600000);
