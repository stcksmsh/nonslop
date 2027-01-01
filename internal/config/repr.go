package config

import (
	"fmt"
	"math"
	"math/big"
	"strconv"
	"strings"
	"unicode"
)

// Moment is a TOML date, time, or both. Python has a class for each.
type Moment struct {
	HasDate, HasTime, HasOffset bool
	Year, Month, Day            int
	Hour, Minute, Second, Micro int
	Offset                      int // seconds east of UTC
}

// Repr writes a config value as Python's repr does, which the error texts quote.
func Repr(value any) string {
	switch v := value.(type) {
	case string:
		return reprString(v)
	case bool:
		if v {
			return "True"
		}
		return "False"
	case int64:
		return strconv.FormatInt(v, 10)
	case *big.Int:
		return v.String()
	case float64:
		return reprFloat(v)
	case Moment:
		return reprMoment(v)
	case []any:
		items := make([]string, len(v))
		for i, item := range v {
			items[i] = Repr(item)
		}
		return "[" + strings.Join(items, ", ") + "]"
	case *Table:
		items := make([]string, len(v.keys))
		for i, key := range v.keys {
			items[i] = reprString(key) + ": " + Repr(v.values[key])
		}
		return "{" + strings.Join(items, ", ") + "}"
	}
	return fmt.Sprintf("%#v", value)
}

func reprString(text string) string {
	quote := '\''
	if strings.Contains(text, "'") && !strings.Contains(text, `"`) {
		quote = '"'
	}
	var b strings.Builder
	b.WriteRune(quote)
	for _, r := range text {
		switch {
		case r == quote || r == '\\':
			b.WriteRune('\\')
			b.WriteRune(r)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case unicode.IsPrint(r):
			b.WriteRune(r)
		case r < 0x100:
			fmt.Fprintf(&b, `\x%02x`, r)
		case r < 0x10000:
			fmt.Fprintf(&b, `\u%04x`, r)
		default:
			fmt.Fprintf(&b, `\U%08x`, r)
		}
	}
	b.WriteRune(quote)
	return b.String()
}

func reprFloat(value float64) string {
	switch {
	case math.IsNaN(value):
		return "nan"
	case math.IsInf(value, 1):
		return "inf"
	case math.IsInf(value, -1):
		return "-inf"
	}
	if size := math.Abs(value); size != 0 && (size < 1e-4 || size >= 1e16) {
		return strconv.FormatFloat(value, 'e', -1, 64)
	}
	text := strconv.FormatFloat(value, 'f', -1, 64)
	if !strings.Contains(text, ".") {
		text += ".0"
	}
	return text
}

func reprMoment(m Moment) string {
	name, fields := "datetime", []int{m.Year, m.Month, m.Day, m.Hour, m.Minute, m.Second, m.Micro}
	switch {
	case !m.HasTime:
		name, fields = "date", fields[:3]
	case !m.HasDate:
		name, fields = "time", fields[3:]
	}
	if m.HasTime && m.Micro == 0 { // Python leaves out trailing zero seconds
		fields = fields[:len(fields)-1]
		if m.Second == 0 {
			fields = fields[:len(fields)-1]
		}
	}
	parts := make([]string, len(fields))
	for i, field := range fields {
		parts[i] = strconv.Itoa(field)
	}
	if m.HasOffset {
		parts = append(parts, "tzinfo="+reprOffset(m.Offset))
	}
	return "datetime." + name + "(" + strings.Join(parts, ", ") + ")"
}

func reprOffset(seconds int) string {
	switch {
	case seconds == 0:
		return "datetime.timezone.utc"
	case seconds < 0:
		return fmt.Sprintf("datetime.timezone(datetime.timedelta(days=-1, seconds=%d))", seconds+24*60*60)
	}
	return fmt.Sprintf("datetime.timezone(datetime.timedelta(seconds=%d))", seconds)
}
