package connector

import "fmt"

// 连接器插件注册表（对应“如何新增连接器插件”）。
// 新增数据源/目标：实现 Reader/Writer，并在 init 或启动时调用 Register* 注册。
var (
	sourceFactories = map[string]func() Reader{}
	sinkFactories   = map[string]func() Writer{}
)

// RegisterSource 注册源连接器工厂。
func RegisterSource(name string, f func() Reader) {
	sourceFactories[name] = f
}

// RegisterSink 注册目标连接器工厂。
func RegisterSink(name string, f func() Writer) {
	sinkFactories[name] = f
}

// NewSource 按名实例化源连接器。
func NewSource(name string) (Reader, error) {
	f, ok := sourceFactories[name]
	if !ok {
		return nil, fmt.Errorf("unknown source connector: %s", name)
	}
	return f(), nil
}

// NewSink 按名实例化目标连接器。
func NewSink(name string) (Writer, error) {
	f, ok := sinkFactories[name]
	if !ok {
		return nil, fmt.Errorf("unknown sink connector: %s", name)
	}
	return f(), nil
}

// RegisteredSources 返回已注册源连接器名（用于控制台/治理目录展示）。
func RegisteredSources() []string {
	names := make([]string, 0, len(sourceFactories))
	for n := range sourceFactories {
		names = append(names, n)
	}
	return names
}

// RegisteredSinks 返回已注册目标连接器名。
func RegisteredSinks() []string {
	names := make([]string, 0, len(sinkFactories))
	for n := range sinkFactories {
		names = append(names, n)
	}
	return names
}
