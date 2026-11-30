# 故障排除

## 常见问题

### 1. API Key 错误

**问题**：`Invalid API Key` 或 `API Key expired`

**解决方法**：
- 先看 `LLM_TYPE` 决定该查哪个键：`ALIYUN` → `ALIYUN_ACCESS_KEY_SECRET`；
  `OPENAI_COMPAT` → `CHAT_API_KEY`（配 `CHAT_BASE_URL`）
- 裁判是**独立端点**：`JUDGE_API_KEY` + `JUDGE_BASE_URL`（当前 SiliconFlow），
  对话能跑**不代表**裁判有额度（见常见问题 5 后面那条）
- ⚠️ 旧版本文写的 `DASHSCOPE_API_KEY` **在项目里不存在**，别再照着改

### 2. 数据库连接失败

**问题**：`Connection refused` 或 `Access denied`

**解决方法**：
- 检查数据库配置是否正确（主机、端口、用户名、密码）
- 确保数据库服务正在运行
- 验证数据库用户权限
- 检查网络连接和防火墙设置

### 3. 向量数据库问题

**问题**：`Permission denied` 或 `Directory not found`

**解决方法**：
- 检查 `data/chromadb` 目录是否存在且有写入权限
- 确保文件权限正确
- 创建缺失的目录：`mkdir -p backend/data/chromadb`

### 4. 前端访问后端 API 失败

**问题**：`CORS error` 或 `Network error`

**解决方法**：
- 检查 CORS 配置是否正确
- 确保后端服务正在运行
- 验证网络连接和防火墙设置
- 检查 API 端点是否正确

### 5. ModelScope 模型加载失败

**问题**：`重排序模型检查失败` / `未配置 RERANKER_MODEL_PATH`

**解决方法**（⚠️ 先确认模式，2026-11-05 起重排默认走 API）：

- 看 `.env` 的 `RERANK_PROVIDER`：默认 **`api`**（`Qwen/Qwen3-Reranker-8B` @ 硅基流动 `/v1/rerank`）
  - `api` 模式**不加载本地模型**，也不需要 `RERANKER_MODEL_PATH`；报这个错先查 `RERANK_API_KEY`
    （`background_init.py:127-131` 在 api 模式会**跳过**本地模型检查）
  - 只有 `local` 模式才需要 `RERANKER_MODEL_PATH` 指向 bge-reranker-v2-m3
- ⚠️ 网上「删掉模型目录重启会自动下载」只对 `local` 模式成立，`api` 下删了也没用

### 6. CUDA 内存不足

**问题**：`CUDA out of memory`

**解决方法**：
- 降低 `max_length` 参数（默认为512）
- 减小 `batch_size`（当前设置为1）
- 只有 `local` 模式能用 GPU；`api` 模式没有 device 概念（`device` 已按 CUDA 可用性自动选，`reorder_service.py:123`）
- 关闭其他占用 GPU 内存的程序

### 7. 依赖安装失败

**问题**：安装 `sentence-transformers` 或 `torch` 失败（⚠️ 版本已锁：`5.3.0` / `2.11.0`，见 `pyproject.toml`）

**解决方法**：
- 更新 pip：`pip install --upgrade pip`
- 使用镜像源：`pip install sentence-transformers torch -i https://pypi.tuna.tsinghua.edu.cn/simple`
- 检查网络连接
- 手动下载预编译包安装

### 8. 端口被占用

**问题**：`Address already in use`

**解决方法**：
- 查找占用端口的进程：`netstat -ano | findstr :8000`（Windows）或 `lsof -i :8000`（Linux）
- 终止占用端口的进程
- 使用不同的端口启动服务

### 9. 文件上传失败

**问题**：`File too large` 或 `Unsupported file type`

**解决方法**：
- 检查文件大小是否超过限制（单个文件20MB，多个文件总计200MB）
- 允许的扩展名是 **`.pdf / .txt / .md / .pptx / .docx`**（`knowledge_service.py:34`），不止 PDF/TXT
- 检查文件权限

### 10. 会话历史丢失

**问题**：无法获取会话历史或会话被意外删除

**解决方法**：

- 检查数据库连接是否正常
- 验证用户权限是否正确
- 检查会话 ID 是否正确

## 日志检查

### 应用日志
- 后端日志位于 `backend/logs/` 目录
- 前端日志可在浏览器控制台查看

### 常见错误模式

#### 模型相关错误
```
RuntimeError: 重排序模型加载失败
```
→ 检查模型路径和文件完整性

#### 数据库错误
```
OperationalError: (2003, "Can't connect to MySQL server")
```
→ 检查数据库连接配置

#### API 错误
```
HTTPException: 401 Unauthorized
```
→ 检查认证令牌是否有效

## 性能问题排查

### 响应缓慢
- 检查数据库查询性能
- 验证向量数据库索引是否正确
- 监控 GPU/CPU 使用率

### 内存占用过高
- 检查模型加载方式
- 优化批次大小
- 考虑使用更小的模型

## 调试技巧

### 启用详细日志
在 `backend/app/core/logger_handler.py` 中设置日志级别为 `DEBUG`

### 测试 API 端点
使用 FastAPI 自动生成的交互式文档：`http://localhost:8000/docs`

### 检查环境变量
```bash
# Windows
echo %DASHSCOPE_API_KEY%

# Linux/Mac
echo $DASHSCOPE_API_KEY
```

## 联系支持

如果问题仍然存在，请提供以下信息：
1. 完整的错误日志
2. 环境配置信息
3. 操作系统和 Python 版本
4. 复现步骤

可以通过项目 GitHub Issues 或联系作者获取帮助。

---

[← 返回首页](../../README.md)