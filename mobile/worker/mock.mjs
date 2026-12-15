// Test-only binding. All storage and synthetic subscriptions stay in memory.
import {DatabaseSync} from 'node:sqlite';

export function database(sql = '') {
  const sqlite = new DatabaseSync(':memory:');
  if (sql) sqlite.exec(sql);
  const own = new WeakMap();
  function prepare(sql, args = []) {
    const stmt = sqlite.prepare(sql);
    const execute = () => {
      const results = stmt.all(...args).map(row => ({...row}));
      const readOnly = /^\s*(?:SELECT|PRAGMA|EXPLAIN)\b/i.test(sql);
      const stats = sqlite.prepare('SELECT changes() AS changes, last_insert_rowid() AS last_row_id').get();
      return {success:true, results, meta:{changes:readOnly ? 0 : stats.changes, last_row_id:stats.last_row_id}};
    };
    const binding = {
      bind(...values) { return prepare(sql, values); },
      async first(column) {
        const row = stmt.get(...args);
        if (!row) return null;
        if (column === undefined) return {...row};
        if (!Object.hasOwn(row,column)) throw new Error('D1_ERROR: unknown column');
        return row[column];
      },
      async all() { return execute(); },
      async run() { return execute(); },
    };
    own.set(binding,execute);
    return binding;
  }
  return {
    prepare,
    async batch(statements) {
      sqlite.exec('BEGIN');
      try {
        const results = statements.map(stmt => own.get(stmt)());
        sqlite.exec('COMMIT');
        return results;
      } catch (error) {
        sqlite.exec('ROLLBACK');
        throw error;
      }
    },
    async exec(sql) {
      sqlite.exec(sql);
      return {count:sql.split(';').filter(part => part.trim()).length,duration:0};
    },
    close() { sqlite.close(); },
  };
}
