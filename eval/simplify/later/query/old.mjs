// Query strings, small lists and a cache.

export function parse(text) {
  const result = {};
  if (text.startsWith("?")) {
    text = text.slice(1);
  }
  const pieces = text.split("&");
  for (let index = 0; index < pieces.length; index++) {
    const piece = pieces[index];
    if (piece === "") {
      continue;
    }
    const at = piece.indexOf("=");
    let key = piece;
    let value = "";
    if (at !== -1) {
      key = piece.slice(0, at);
      value = piece.slice(at + 1);
    }
    if (Object.hasOwn(result, key)) {
      if (Array.isArray(result[key])) {
        result[key].push(value);
      } else {
        result[key] = [result[key], value];
      }
    } else {
      result[key] = value;
    }
  }
  return result;
}

export function groupBy(rows, field) {
  const groups = new Map();
  for (const row of rows) {
    const key = row[field];
    if (groups.has(key)) {
      const list = groups.get(key);
      list.push(row);
    } else {
      const list = [];
      list.push(row);
      groups.set(key, list);
    }
  }
  return groups;
}

export function* chunks(items, size) {
  if (size < 1) {
    throw new RangeError("size must be at least 1, got " + size);
  }
  let chunk = [];
  for (const item of items) {
    chunk.push(item);
    if (chunk.length === size) {
      yield chunk;
      chunk = [];
    }
  }
  if (chunk.length > 0) {
    yield chunk;
  }
}

export function sortBy(rows, field) {
  const copy = [];
  for (const row of rows) {
    copy.push(row);
  }
  copy.sort(function (a, b) {
    if (a[field] < b[field]) {
      return -1;
    }
    if (a[field] > b[field]) {
      return 1;
    }
    return 0;
  });
  return copy;
}

export function average(numbers) {
  if (numbers.length === 0) {
    return null;
  }
  let total = 0;
  for (let index = 0; index < numbers.length; index++) {
    total = total + numbers[index];
  }
  return total / numbers.length;
}

export function unique(items) {
  const seen = new Set();
  const result = [];
  for (const item of items) {
    if (!seen.has(item)) {
      seen.add(item);
    }
  }
  for (const item of seen) {
    result.push(item);
  }
  return result;
}

export class Recent {
  #names = [];
  #values = new Map();

  constructor(size) {
    this.size = size;
  }

  get(name) {
    name = String(name);
    if (!this.#values.has(name)) {
      return undefined;
    }
    const at = this.#names.indexOf(name);
    this.#names.splice(at, 1);
    this.#names.push(name);
    return this.#values.get(name);
  }

  set(name, value) {
    name = String(name);
    if (this.#values.has(name)) {
      const at = this.#names.indexOf(name);
      this.#names.splice(at, 1);
    }
    this.#names.push(name);
    this.#values.set(name, value);
    if (this.#names.length > this.size) {
      const oldest = this.#names.shift();
      this.#values.delete(oldest);
    }
  }

  list() {
    const result = [];
    for (const name of this.#names) {
      result.push([name, this.#values.get(name)]);
    }
    return result;
  }
}
