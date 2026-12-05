-- Run after schema.sql on a scratch database. Each block must behave as labelled.
SET search_path = titan;
\set ON_ERROR_STOP 0

\echo 'EXPECT OK: options account at 100 SAR'
INSERT INTO account VALUES ('ibkr-opt','ibkr','paper','USD',100,TRUE,FALSE);
\echo 'EXPECT ERROR: options account above 100 SAR'
INSERT INTO account VALUES ('ibkr-opt2','ibkr','paper','USD',100.01,TRUE,FALSE);
\echo 'EXPECT OK: stocks account 4900 SAR (total 5000)'
INSERT INTO account VALUES ('ibkr-stk','ibkr','paper','USD',4900,FALSE,FALSE);
\echo 'EXPECT ERROR: total allocation above 5000 SAR'
INSERT INTO account VALUES ('binance','binance','paper','USDT',1,FALSE,FALSE);
\echo 'EXPECT ERROR: paper account cannot be live_enabled'
INSERT INTO account VALUES ('x','ibkr','paper','USD',0,FALSE,TRUE);

INSERT INTO instrument(symbol, market, currency) VALUES ('AAPL','us_equity','USD');
INSERT INTO order_request(client_order_id, account_id, environment, instrument_id, side, intent, quantity, order_type)
  VALUES ('c1','ibkr-stk','paper',1,'buy','open',1,'limit');
\echo 'EXPECT ERROR: duplicate client_order_id'
INSERT INTO order_request(client_order_id, account_id, environment, instrument_id, side, intent, quantity, order_type)
  VALUES ('c1','ibkr-stk','paper',1,'buy','open',1,'limit');
\echo 'EXPECT ERROR: paper event not marked simulated'
INSERT INTO order_event(client_order_id, status, environment, simulated, event_ts) VALUES ('c1','filled','paper',FALSE,now());
\echo 'EXPECT OK: paper simulated event'
INSERT INTO order_event(client_order_id, status, environment, simulated, event_ts) VALUES ('c1','filled','paper',TRUE,now());
\echo 'EXPECT ERROR: order_event is append-only'
UPDATE order_event SET filled_qty = 5;
\echo 'EXPECT ERROR: audit_log is append-only'
INSERT INTO audit_log(kind,payload) VALUES ('t','{}');
DELETE FROM audit_log;

INSERT INTO strategy(name) VALUES ('s');
INSERT INTO strategy_version(strategy_id, version, code_hash, params, status) VALUES (1,'1.0','abc','{"a":1}','paper');
\echo 'EXPECT ERROR: frozen strategy version params'
UPDATE strategy_version SET params='{"a":2}' WHERE id=1;
\echo 'EXPECT ERROR: frozen strategy version cannot go back to research'
UPDATE strategy_version SET status='research' WHERE id=1;
\echo 'EXPECT ERROR: duplicate equity instrument (NULLS NOT DISTINCT)'
INSERT INTO instrument(symbol, market, currency) VALUES ('AAPL','us_equity','USD');
\echo 'EXPECT ERROR: option without strike/expiry'
INSERT INTO instrument(symbol, market, currency) VALUES ('X','us_options','USD');
\echo 'EXPECT ERROR: second kill switch row'
INSERT INTO kill_switch_state(engaged, changed_by) VALUES (true,'owner');
INSERT INTO kill_switch_state(id, engaged, changed_by) VALUES (true,false,'owner');
