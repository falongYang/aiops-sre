package connector

import (
	"reflect"
	"time"
)

// InferSchema 从样本记录推断 Schema（对应详细设计 4.3 自动 Schema 发现）。
// 真实实现为 Crawler：读取样本 -> 推断类型 -> 生成字段映射 -> 写元数据目录；
// 结构变更触发版本记录与告警（学 Glue Crawler）。此处给出骨架实现。
func InferSchema(source string, records []Record) *Schema {
	s := &Schema{Source: source, DiscoveredAt: time.Now()}
	if len(records) == 0 {
		return s
	}
	// 合并所有样本出现的键，类型取首个非 nil 值推断（骨架策略）。
	seen := map[string]bool{}
	for _, rec := range records {
		for name, v := range rec {
			if seen[name] {
				continue
			}
			seen[name] = true
			s.Fields = append(s.Fields, Field{Name: name, Type: inferType(v)})
		}
	}
	return s
}

func inferType(v interface{}) string {
	if v == nil {
		return "null"
	}
	switch reflect.TypeOf(v).Kind() {
	case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64,
		reflect.Uint, reflect.Uint8, reflect.Uint16, reflect.Uint32, reflect.Uint64:
		return "int64"
	case reflect.Float32, reflect.Float64:
		return "float64"
	case reflect.Bool:
		return "bool"
	case reflect.String:
		return "string"
	default:
		if _, ok := v.(time.Time); ok {
			return "time"
		}
		return "string"
	}
}
