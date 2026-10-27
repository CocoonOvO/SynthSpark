"""
内置服务（随仓库发布，入库）。

与 `impl/` 的区别只有归属与默认状态：
- 这里的服务**入库**，由仓库维护者实现，默认**关闭**（模块声明 `default_enabled = False`），
  部署方把对应 `env_flag` 环境变量置 true 才挂载；
- `impl/` 是部署者自己写的服务（gitignored），默认开启。

两者共用同一套契约与挂载前缀（`/api/services/{name}/`），见 `../README.md`。
"""
