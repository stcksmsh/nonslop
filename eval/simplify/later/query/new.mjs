// Query strings, small lists and a cache.

export function parse(text) {
  const result = {};
  for (const piece of text.replace(/^\?/, "").split("&")) {
    if (piece === "") continue;
    const [key] = piece.split("=", 1);
    const value = piece.slice(key.length + 1);
    result[key] = Object.hasOwn(result, key) ? [result[key], value].flat() : value;
  }
  return result;
}

export function groupBy(rows, field) {
  const groups = new Map();
  for (const row of rows) {
    if (!groups.has(row[field])) groups.set(row[field], []);
    groups.get(row[field]).push(row);
  }
  return groups;
}

export function* chunks(items, size) {
  if (size < 1) {
    throw new RangeError(`size must be at least 1, got ${size}`);
  }
  let chunk = [];
  for (const item of items) {
    chunk.push(item);
    if (chunk.length === size) {
      yield chunk;
      chunk = [];
    }
  }
  if (chunk.length) yield chunk;
}

export function sortBy(rows, field) {
  return [...rows].sort((a, b) => (a[field] > b[field]) - (a[field] < b[field]));
}

export function average(numbers) {
  if (numbers.length === 0) return null;
  return numbers.reduce((total, number) => total + number, 0) / numbers.length;
}

export function unique(items) {
  return [...new Set(items)];
}

export class Recent {
  #values = new Map();

  constructor(size) {
    this.size = size;
  }

  get(name) {
    name = String(name);
    if (!this.#values.has(name)) return undefined;
    const value = this.#values.get(name);
    this.#values.delete(name);
    this.#values.set(name, value);
    return value;
  }

  set(name, value) {
    name = String(name);
    this.#values.delete(name);
    this.#values.set(name, value);
    if (this.#values.size > this.size) {
      this.#values.delete(this.#values.keys().next().value);
    }
  }

  list() {
    return [...this.#values];
  }
}
