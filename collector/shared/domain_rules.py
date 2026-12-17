"""Topic patterns: (regex, label). Kept in step with the app's matcher by hand."""

DOMAIN_RULES = [
 (
  "\\b(video|videos|media|cdn|transcode|transcoding|streaming)\\b",
  "Media Infrastructure & Video Pipelines"
 ),
 (
  "\\b(storage|object storage|block storage|file systems?|filesystems?)\\b",
  "Storage Systems"
 ),
 (
  "\\b(image|vision|multimodal|workflow|workflows)\\b",
  "Video & Image Workflow Automation"
 ),
 (
  "\\b(transformation|transformations|dubbing|generation|genai|diffusion)\\b",
  "AI/ML Content Transformations"
 ),
 (
  "\\b(real-time|serving|latency|throughput|edge)\\b",
  "Real-Time High-Throughput Serving"
 ),
 (
  "\\b(observability|agentic|telemetry|monitoring|tracing)\\b",
  "Agentic Observability & Platform Telemetry"
 ),
 (
  "\\b(consumer|product|creator|recsys|personalization)\\b",
  "High-DAU Consumer & Creator Product Scale"
 ),
 (
  "\\b(fintech|payment|payments|billing)\\b",
  "Financial Infrastructure & Payment APIs"
 ),
 (
  "\\b(gpu|compute|cluster|interconnect)\\b",
  "Compute Cluster & GPU Infrastructure"
 ),
 (
  "\\b(inference|model serving|quantization|vllm|time-to-first-token|tokens per second)\\b",
  "Model Inference & Serving"
 ),
 (
  "\\b(machine learning|ml platform|mlops|model training|training infrastructure|feature store)\\b",
  "Machine Learning Platforms"
 ),
 (
  "\\b(llms?|large language models?|generative ai|foundation models?|agents?|agentic|ai coding)\\b",
  "LLMs & AI Agents"
 ),
 (
  "\\b(evaluation|evals|ai safety|alignment|red teaming)\\b",
  "AI Evaluation & Safety"
 ),
 (
  "\\b(search|ranking|retrieval|recommendation|recommendations|relevance)\\b",
  "Search, Ranking & Recommendations"
 ),
 (
  "\\b(data platform|data infrastructure|data pipelines?|warehouse|lakehouse|etl|analytics platform|spark)\\b",
  "Data Infrastructure"
 ),
 (
  "\\b(security|identity|authentication|zero trust|threat|fraud)\\b",
  "Security & Identity"
 ),
 (
  "\\b(developer tools|developer experience|devex|ci/cd|build systems|release engineering|developer platform)\\b",
  "Developer Tools & Productivity"
 ),
 (
  "\\b(kubernetes|cloud infrastructure|distributed systems|platform engineering|infrastructure platform)\\b",
  "Cloud & Distributed Infrastructure"
 ),
 (
  "\\b(reliability|sre|site reliability|incident|uptime|availability)\\b",
  "Reliability Engineering"
 ),
 (
  "\\b(mobile|ios|android)\\b",
  "Mobile Platforms"
 )
]
