package config

import (
	"errors"
	"fmt"
	"math/big"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/BurntSushi/toml"
)

// Python's reader (tomllib) fails where its stack ends: after about 980 nested calls, two for an array
// inside another and three for an inline table. A key is limited to 1000 parts.
const (
	maxFrames   = 980
	maxKeyParts = 1000
	maxDigits   = 4300 // of a decimal integer
)

// parse reads a config as Python's tomllib reads it, which knows TOML 1.0 and nothing of 1.1.
//
// The library checks the syntax and decodes the values. It follows TOML 1.1, accepts some tables that are
// declared twice, refuses integers beyond 64 bits, and returns no key order. So a second pass (reader) walks
// the text the library accepted, refuses what tomllib refuses, and puts the library's values in order.
func parse(data []byte) (*Table, error) {
	if err := checkUTF8(data); err != nil {
		return nil, err
	}
	src := strings.ReplaceAll(string(data), "\r\n", "\n")
	if strings.HasPrefix(src, "\ufeff") {
		return nil, syntaxError(src, 0, "the file starts with a byte order mark")
	}
	if at := strings.IndexByte(src, '\r'); at >= 0 {
		return nil, syntaxError(src, at, "carriage return without a line feed")
	}
	values, tooBig, err := decode(src)
	if err != nil {
		return nil, err
	}
	r := &reader{src: src, tooBig: tooBig, decoded: map[*Table]map[string]any{}, root: newTable(), seen: &namespace{}}
	r.decoded[r.root] = values
	if err := r.document(); err != nil {
		return nil, err
	}
	return r.root, nil
}

func syntaxError(src string, at int, text string) error {
	before := src[:at]
	return &Error{fmt.Sprintf("%s: %s (at line %d, column %d)", Name, text,
		strings.Count(before, "\n")+1, utf8.RuneCountInString(before[strings.LastIndex(before, "\n")+1:])+1)}
}

// decode runs the library. A number too big for it is read as 0 instead, and the offset of each is returned.
func decode(src string) (values map[string]any, tooBig map[int]bool, err error) {
	defer func() {
		if r := recover(); r != nil { // the library panics on what it takes for its own bugs; refuse the file
			err = &Error{fmt.Sprintf("%s: %v", Name, r)}
		}
	}()
	tooBig = map[int]bool{}
	for {
		values = nil
		_, err := toml.Decode(src, &values)
		if err == nil {
			return values, tooBig, nil
		}
		var failure toml.ParseError
		if !errors.As(err, &failure) || !strings.Contains(failure.Message, " is out of range for ") {
			return nil, nil, &Error{fmt.Sprintf("%s: %v", Name, err)}
		}
		at, size := failure.Position.Start, failure.Position.Len
		tooBig[at] = true
		src = src[:at] + "0" + strings.Repeat(" ", size-1) + src[at+size:]
	}
}

// checkUTF8 returns Python's UnicodeDecodeError for the first bytes that are not UTF-8.
func checkUTF8(data []byte) error {
	at := 0
	for at < len(data) {
		r, size := utf8.DecodeRune(data[at:])
		if r == utf8.RuneError && size == 1 {
			break
		}
		at += size
	}
	if at == len(data) {
		return nil
	}
	reason, size := "invalid start byte", 1
	need, low, high := 0, byte(0x80), byte(0xbf) // bytes that must follow, and the range of the first of them
	switch first := data[at]; {
	case first >= 0xc2 && first <= 0xdf:
		need = 1
	case first >= 0xe0 && first <= 0xef:
		need = 2
		if first == 0xe0 {
			low = 0xa0
		} else if first == 0xed {
			high = 0x9f
		}
	case first >= 0xf0 && first <= 0xf4:
		need = 3
		if first == 0xf0 {
			low = 0x90
		} else if first == 0xf4 {
			high = 0x8f
		}
	}
	if need > 0 {
		reason = "invalid continuation byte"
		for ; size <= need; size++ {
			if at+size == len(data) {
				reason = "unexpected end of data"
				break
			}
			if next := data[at+size]; next < low || next > high {
				break
			}
			low, high = 0x80, 0xbf
		}
	}
	where := fmt.Sprintf("byte 0x%02x in position %d", data[at], at)
	if size > 1 {
		where = fmt.Sprintf("bytes in position %d-%d", at, at+size-1)
	}
	return &Fault{"UnicodeDecodeError", fmt.Sprintf("'utf-8' codec can't decode %s: %s", where, reason)}
}

// namespace holds what tomllib notes about a key path, to refuse a table that is declared twice.
type namespace struct {
	explicit bool // declared by a header or a dotted key: no header may open it again
	frozen   bool // an array or inline table: nothing may be added to it
	below    map[string]*namespace
}

func (n *namespace) at(path []string) *namespace {
	for _, key := range path {
		next := n.below[key]
		if next == nil {
			next = &namespace{}
			if n.below == nil {
				n.below = map[string]*namespace{}
			}
			n.below[key] = next
		}
		n = next
	}
	return n
}

func (n *namespace) isExplicit(path []string) bool {
	for _, key := range path {
		if n = n.below[key]; n == nil {
			return false
		}
	}
	return n.explicit
}

// isFrozen also counts a frozen table around the path.
func (n *namespace) isFrozen(path []string) bool {
	for _, key := range path {
		if n = n.below[key]; n == nil {
			return false
		} else if n.frozen {
			return true
		}
	}
	return false
}

// reader walks a text that the library accepted, so it does not look for other syntax errors.
type reader struct {
	src     string
	pos     int
	frames  int
	tooBig  map[int]bool
	root    *Table
	decoded map[*Table]map[string]any // the library's values of each table read so far
	seen    *namespace
}

func (r *reader) fail(text string) error { return syntaxError(r.src, r.pos, text) }

// peek returns the next byte, 0 at the end.
func (r *reader) peek() byte {
	if r.pos < len(r.src) {
		return r.src[r.pos]
	}
	return 0
}

func (r *reader) skip(chars string) {
	for r.pos < len(r.src) && strings.IndexByte(chars, r.src[r.pos]) >= 0 {
		r.pos++
	}
}

// token takes the text up to the first of the ending characters.
func (r *reader) token(ends string) string {
	rest := r.src[r.pos:]
	if end := strings.IndexAny(rest, ends); end >= 0 {
		rest = rest[:end]
	}
	r.pos += len(rest)
	return rest
}

func (r *reader) document() error {
	var header []string
	var dotted [][]string // opened by dotted keys since the last header
	for {
		r.skip(" \t\n")
		switch r.peek() {
		case 0:
			return nil
		case '#':
			r.token("\n")
		case '[':
			for _, path := range dotted {
				r.seen.at(path).explicit = true
			}
			dotted = nil
			var err error
			if header, err = r.header(); err != nil {
				return err
			}
		default:
			key, err := r.keyValue(header)
			if err != nil {
				return err
			}
			for i := 1; i < len(key); i++ {
				dotted = append(dotted, slices.Concat(header, key[:i]))
			}
		}
	}
}

func (r *reader) header() ([]string, error) {
	list := strings.HasPrefix(r.src[r.pos:], "[[")
	r.skip("[")
	path, err := r.key()
	if err != nil {
		return nil, err
	}
	if r.seen.isFrozen(path) || !list && r.seen.isExplicit(path) {
		return nil, r.fail(fmt.Sprintf("Cannot declare %s twice", Repr(anys(path))))
	}
	if list {
		*r.seen.at(path) = namespace{} // the next element starts empty
	}
	r.seen.at(path).explicit = true
	if list {
		err = r.appendTable(path)
	} else {
		_, err = r.open(r.root, path, true)
	}
	r.skip("]")
	return path, err
}

// open returns the table at path below from, and creates what is missing on the way. With lists, a step
// into a list of tables goes to its last element.
func (r *reader) open(from *Table, path []string, lists bool) (*Table, error) {
	for _, key := range path {
		value, ok := from.Get(key)
		if !ok {
			values, ok := r.decoded[from][key].(map[string]any)
			if !ok {
				return nil, r.fail("Cannot overwrite a value")
			}
			table := newTable()
			r.decoded[table] = values
			from.set(key, table)
			value = table
		}
		if list, ok := value.([]any); ok && lists && len(list) > 0 {
			value = list[len(list)-1]
		}
		table, ok := value.(*Table)
		if !ok {
			return nil, r.fail("Cannot overwrite a value")
		}
		from = table
	}
	return from, nil
}

func (r *reader) appendTable(path []string) error {
	last := len(path) - 1
	from, err := r.open(r.root, path[:last], true)
	if err != nil {
		return err
	}
	value, exists := from.Get(path[last])
	list, ok := value.([]any)
	all, decoded := r.decoded[from][path[last]].([]map[string]any)
	if exists && !ok || !decoded || len(list) >= len(all) {
		return r.fail("Cannot overwrite a value")
	}
	table := newTable()
	r.decoded[table] = all[len(list)]
	from.set(path[last], append(list, table))
	return nil
}

func (r *reader) keyValue(header []string) ([]string, error) {
	key, err := r.key()
	if err != nil {
		return nil, err
	}
	path := slices.Concat(header, key)
	for i := len(header) + 1; i < len(path); i++ {
		if r.seen.isExplicit(path[:i]) {
			return nil, r.fail(fmt.Sprintf("Cannot redefine namespace %s", Repr(anys(path[:i]))))
		}
	}
	above, name := path[:len(path)-1], path[len(path)-1]
	if r.seen.isFrozen(above) {
		return nil, r.fail(fmt.Sprintf("Cannot mutate immutable namespace %s", Repr(anys(above))))
	}
	table, err := r.open(r.root, above, true)
	if err != nil {
		return nil, err
	}
	fixed, err := r.assign(table, name)
	if fixed {
		r.seen.at(path).frozen = true
	}
	return key, err
}

// assign reads the value that follows a key into the table. It reports whether nothing may be added to
// that value later, as for every array and inline table.
func (r *reader) assign(table *Table, name string) (bool, error) {
	if _, ok := table.Get(name); ok {
		return false, r.fail("Cannot overwrite a value")
	}
	r.skip(" \t=")
	value, err := r.value(r.decoded[table][name])
	if err != nil {
		return false, err
	}
	table.set(name, value)
	switch value.(type) {
	case []any, *Table:
		return true, nil
	}
	return false, nil
}

func (r *reader) key() ([]string, error) {
	var path []string
	for {
		r.skip(" \t")
		var part string
		switch r.peek() {
		case '"', '\'':
			start := r.pos
			if err := r.quoted(); err != nil {
				return nil, err
			}
			part = r.src[start+1 : r.pos-1]
			if r.src[start] == '"' && strings.Contains(part, `\`) {
				var holder struct{ Key string }
				if _, err := toml.Decode("key="+r.src[start:r.pos], &holder); err != nil {
					return nil, &Error{fmt.Sprintf("%s: %v", Name, err)}
				}
				part = holder.Key
			}
		default:
			part = r.token(" \t.=]")
		}
		path = append(path, part)
		if len(path) > maxKeyParts {
			return nil, &Fault{"RecursionError", fmt.Sprintf("TOML key has more than the allowed %d parts", maxKeyParts)}
		}
		r.skip(" \t")
		if r.peek() != '.' {
			return path, nil
		}
		r.pos++
	}
}

// quoted skips a string of any of the four kinds.
func (r *reader) quoted() error {
	quote := r.src[r.pos : r.pos+1]
	if triple := strings.Repeat(quote, 3); strings.HasPrefix(r.src[r.pos:], triple) {
		quote = triple
	}
	r.pos += len(quote)
	for !strings.HasPrefix(r.src[r.pos:], quote) {
		if r.src[r.pos] == '\\' && quote[0] == '"' {
			if r.pos++; r.src[r.pos] == 'e' || r.src[r.pos] == 'x' {
				return r.fail(`Unescaped '\' in a string`) // both escapes are new in TOML 1.1
			}
		}
		r.pos++
	}
	r.pos += len(quote)
	if len(quote) == 3 { // up to two more quotes belong to the string
		for range 2 {
			if r.peek() == quote[0] {
				r.pos++
			}
		}
	}
	return nil
}

func (r *reader) value(decoded any) (any, error) {
	switch r.peek() {
	case '"', '\'':
		return decoded, r.quoted()
	case '[':
		return r.nested(2, decoded, r.array)
	case '{':
		return r.nested(3, decoded, r.inlineTable)
	}
	start := r.pos
	if _, ok := decoded.(time.Time); ok {
		moment, ok := parseMoment(strings.TrimSpace(r.token("\n,]}#")))
		if !ok {
			return nil, r.fail("Invalid date or datetime")
		}
		return moment, nil
	}
	text := r.token(" \t\n,]}#")
	if r.tooBig[start] {
		return bigNumber(text)
	}
	return decoded, nil
}

func (r *reader) nested(frames int, decoded any, read func(any) (any, error)) (any, error) {
	r.frames += frames
	defer func() { r.frames -= frames }()
	if r.frames > maxFrames {
		return nil, &Fault{"RecursionError", "maximum recursion depth exceeded"}
	}
	return read(decoded)
}

func (r *reader) array(decoded any) (any, error) {
	values, ok := decoded.([]any)
	if !ok {
		return nil, r.fail("Cannot read this array")
	}
	list := make([]any, 0, len(values))
	r.pos++
	for {
		r.skip(" \t\n,")
		switch r.peek() {
		case '#':
			r.token("\n")
			continue
		case ']':
			r.pos++
			return list, nil
		}
		if len(list) == len(values) {
			return nil, r.fail("Cannot read this array")
		}
		value, err := r.value(values[len(list)])
		if err != nil {
			return nil, err
		}
		list = append(list, value)
	}
}

func (r *reader) inlineTable(decoded any) (any, error) {
	values, ok := decoded.(map[string]any)
	if !ok {
		return nil, r.fail("Cannot read this inline table")
	}
	table, seen := newTable(), &namespace{}
	r.decoded[table] = values
	r.pos++
	r.skip(" \t")
	if r.peek() == '}' {
		r.pos++
		return table, nil
	}
	for {
		r.skip(" \t")
		if strings.IndexByte("\n#}", r.peek()) >= 0 { // all three are new in TOML 1.1
			return nil, r.fail("A comma in an inline table must be followed by a key on the same line")
		}
		path, err := r.key()
		if err != nil {
			return nil, err
		}
		if seen.isFrozen(path) {
			return nil, r.fail(fmt.Sprintf("Cannot mutate immutable namespace %s", Repr(anys(path))))
		}
		last := len(path) - 1
		within, err := r.open(table, path[:last], false)
		if err != nil {
			return nil, err
		}
		fixed, err := r.assign(within, path[last])
		if err != nil {
			return nil, err
		}
		if fixed {
			seen.at(path).frozen = true
		}
		r.skip(" \t")
		switch r.peek() {
		case '}':
			r.pos++
			return table, nil
		case ',':
			r.pos++
		default:
			return nil, r.fail("An inline table must end on the line it starts on")
		}
	}
}

// bigNumber reads a number that is out of the library's range, as Python does: an integer has no limit but
// that on its digits, and a float becomes infinite.
func bigNumber(text string) (any, error) {
	prefixed := strings.HasPrefix(text, "0x") || strings.HasPrefix(text, "0o") || strings.HasPrefix(text, "0b")
	if !prefixed && strings.ContainsAny(text, ".eE") {
		value, _ := strconv.ParseFloat(strings.ReplaceAll(text, "_", ""), 64) // the error says it is infinite
		return value, nil
	}
	if digits := len(strings.Trim(strings.ReplaceAll(text, "_", ""), "+-")); !prefixed && digits > maxDigits {
		return nil, &Fault{"ValueError", fmt.Sprintf("Exceeds the limit (%d digits) for integer string conversion: "+
			"value has %d digits; use sys.set_int_max_str_digits() to increase the limit", maxDigits, digits)}
	}
	value, ok := new(big.Int).SetString(text, 0)
	if !ok {
		return nil, &Error{fmt.Sprintf("%s: Invalid number %s", Name, text)}
	}
	return value, nil
}

// parseMoment reads a date, a time or both in the forms of TOML 1.0, which has seconds in every time. The
// library has checked that the day and the time exist, except in the year 0.
func parseMoment(text string) (Moment, bool) {
	var m Moment
	if fields, rest, ok := digits(text, "0000-00-00"); ok {
		m.HasDate, m.Year, m.Month, m.Day = true, fields[0], fields[1], fields[2]
		if rest == "" {
			return m, m.Year > 0
		}
		if strings.IndexByte("Tt ", rest[0]) < 0 {
			return m, false
		}
		text = rest[1:]
	}
	fields, rest, ok := digits(text, "00:00:00")
	if !ok || m.HasDate && m.Year == 0 {
		return m, false
	}
	m.HasTime, m.Hour, m.Minute, m.Second = true, fields[0], fields[1], fields[2]
	if fraction, ok := strings.CutPrefix(rest, "."); ok {
		rest = strings.TrimLeft(fraction, "0123456789")
		fraction = fraction[:len(fraction)-len(rest)]
		if fraction == "" {
			return m, false
		}
		m.Micro, _ = strconv.Atoi((fraction + "00000")[:6])
	}
	if rest == "" {
		return m, true
	}
	m.HasOffset = true
	if rest == "Z" || rest == "z" {
		return m, m.HasDate
	}
	offset, end, ok := digits(rest[1:], "00:00")
	if !ok || end != "" || !m.HasDate || offset[0] > 23 || offset[1] > 59 {
		return m, false
	}
	m.Offset = offset[0]*3600 + offset[1]*60
	if rest[0] == '-' {
		m.Offset = -m.Offset
	}
	return m, rest[0] == '+' || rest[0] == '-'
}

// digits reads numbers from the start of text in the given shape, in which 0 stands for a digit.
func digits(text, shape string) (fields []int, rest string, ok bool) {
	if len(text) < len(shape) {
		return nil, text, false
	}
	number := 0
	for i := range len(shape) {
		c := text[i]
		if shape[i] != '0' {
			if c != shape[i] {
				return nil, text, false
			}
			fields, number = append(fields, number), 0
			continue
		}
		if c < '0' || c > '9' {
			return nil, text, false
		}
		number = number*10 + int(c-'0')
	}
	return append(fields, number), text[len(shape):], true
}

func anys(path []string) []any {
	list := make([]any, len(path))
	for i, part := range path {
		list[i] = part
	}
	return list
}
