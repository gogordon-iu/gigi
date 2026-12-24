#include <algorithm>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include <opencv2/opencv.hpp>

#include "rkllm.h"
#include "rknn_api.h"

namespace {

struct VisionContext {
    rknn_context rknn_ctx = 0;
    rknn_input_output_num io_num{};
    rknn_tensor_attr* input_attrs = nullptr;
    rknn_tensor_attr* output_attrs = nullptr;
    int model_channel = 0;
    int model_width = 0;
    int model_height = 0;
    int model_image_token = 0;
    int model_embed_size = 0;
};

struct BridgeState {
    LLMHandle llm_handle = nullptr;
    VisionContext vision;
    std::vector<float> img_embed;
    std::mutex call_mutex;
    std::mutex resp_mutex;
    std::condition_variable resp_cv;
    std::string resp_buffer;
    bool resp_ready = false;
    bool resp_error = false;
};

BridgeState g_state;

int ResultCallback(RKLLMResult* result, void* userdata, LLMCallState state) {
    auto* st = static_cast<BridgeState*>(userdata);
    if (!st) return -1;

    if (state == RKLLM_RUN_NORMAL) {
        if (result && result->text) {
            std::lock_guard<std::mutex> lk(st->resp_mutex);
            st->resp_buffer += result->text;
        }
    } else if (state == RKLLM_RUN_WAITING) {
        return 0;
    } else if (state == RKLLM_RUN_FINISH) {
        std::lock_guard<std::mutex> lk(st->resp_mutex);
        st->resp_ready = true;
        st->resp_cv.notify_all();
    } else if (state == RKLLM_RUN_ERROR) {
        std::lock_guard<std::mutex> lk(st->resp_mutex);
        st->resp_error = true;
        st->resp_ready = true;
        st->resp_cv.notify_all();
    }
    return 0;
}

cv::Mat Expand2Square(const cv::Mat& img, const cv::Scalar& bg) {
    if (img.cols == img.rows) return img.clone();
    int size = std::max(img.cols, img.rows);
    cv::Mat out(size, size, img.type(), bg);
    int x_off = (size - img.cols) / 2;
    int y_off = (size - img.rows) / 2;
    img.copyTo(out(cv::Rect(x_off, y_off, img.cols, img.rows)));
    return out;
}

int InitVisionEncoder(const char* model_path) {
    rknn_context ctx = 0;
    int ret = rknn_init(&ctx, const_cast<char*>(model_path), 0, 0, nullptr);
    if (ret < 0) return -10;

    rknn_set_core_mask(ctx, RKNN_NPU_CORE_0_1_2);

    rknn_input_output_num io_num{};
    ret = rknn_query(ctx, RKNN_QUERY_IN_OUT_NUM, &io_num, sizeof(io_num));
    if (ret != RKNN_SUCC) {
        rknn_destroy(ctx);
        return -11;
    }

    auto* in_attrs = static_cast<rknn_tensor_attr*>(
        std::calloc(io_num.n_input, sizeof(rknn_tensor_attr)));
    auto* out_attrs = static_cast<rknn_tensor_attr*>(
        std::calloc(io_num.n_output, sizeof(rknn_tensor_attr)));
    if (!in_attrs || !out_attrs) {
        std::free(in_attrs);
        std::free(out_attrs);
        rknn_destroy(ctx);
        return -12;
    }

    for (uint32_t i = 0; i < io_num.n_input; ++i) {
        in_attrs[i].index = i;
        rknn_query(ctx, RKNN_QUERY_INPUT_ATTR, &in_attrs[i], sizeof(rknn_tensor_attr));
    }
    for (uint32_t i = 0; i < io_num.n_output; ++i) {
        out_attrs[i].index = i;
        rknn_query(ctx, RKNN_QUERY_OUTPUT_ATTR, &out_attrs[i], sizeof(rknn_tensor_attr));
    }

    int img_tokens = 0;
    int embed_size = 0;
    for (int i = 0; i < 4; ++i) {
        if (out_attrs[0].dims[i] > 1) {
            img_tokens = static_cast<int>(out_attrs[0].dims[i]);
            embed_size = static_cast<int>(out_attrs[0].dims[i + 1]);
            break;
        }
    }

    g_state.vision.rknn_ctx = ctx;
    g_state.vision.io_num = io_num;
    g_state.vision.input_attrs = in_attrs;
    g_state.vision.output_attrs = out_attrs;
    g_state.vision.model_image_token = img_tokens;
    g_state.vision.model_embed_size = embed_size;

    if (in_attrs[0].fmt == RKNN_TENSOR_NCHW) {
        g_state.vision.model_channel = static_cast<int>(in_attrs[0].dims[1]);
        g_state.vision.model_height = static_cast<int>(in_attrs[0].dims[2]);
        g_state.vision.model_width = static_cast<int>(in_attrs[0].dims[3]);
    } else {
        g_state.vision.model_height = static_cast<int>(in_attrs[0].dims[1]);
        g_state.vision.model_width = static_cast<int>(in_attrs[0].dims[2]);
        g_state.vision.model_channel = static_cast<int>(in_attrs[0].dims[3]);
    }

    size_t vec_size = static_cast<size_t>(img_tokens) * static_cast<size_t>(embed_size) *
                      static_cast<size_t>(io_num.n_output);
    g_state.img_embed.assign(vec_size, 0.0f);
    return 0;
}

int EncodeImageToEmbed(const cv::Mat& bgr_img) {
    if (bgr_img.empty() || g_state.vision.rknn_ctx == 0) return -20;

    cv::Mat rgb_img;
    cv::cvtColor(bgr_img, rgb_img, cv::COLOR_BGR2RGB);
    cv::Mat square_img = Expand2Square(rgb_img, cv::Scalar(127.5, 127.5, 127.5));
    cv::Mat resized;
    cv::resize(
        square_img,
        resized,
        cv::Size(g_state.vision.model_width, g_state.vision.model_height),
        0,
        0,
        cv::INTER_LINEAR);

    if (!resized.isContinuous()) resized = resized.clone();

    rknn_input inputs[1];
    std::memset(inputs, 0, sizeof(inputs));
    inputs[0].index = 0;
    inputs[0].type = RKNN_TENSOR_UINT8;
    inputs[0].fmt = RKNN_TENSOR_NHWC;
    inputs[0].size = static_cast<uint32_t>(
        g_state.vision.model_width * g_state.vision.model_height * g_state.vision.model_channel);
    inputs[0].buf = resized.data;

    int ret = rknn_inputs_set(g_state.vision.rknn_ctx, 1, inputs);
    if (ret < 0) return -21;

    ret = rknn_run(g_state.vision.rknn_ctx, nullptr);
    if (ret < 0) return -22;

    std::vector<rknn_output> outputs(g_state.vision.io_num.n_output);
    std::memset(outputs.data(), 0, outputs.size() * sizeof(rknn_output));
    for (uint32_t j = 0; j < g_state.vision.io_num.n_output; ++j) {
        outputs[j].want_float = 1;
    }

    ret = rknn_outputs_get(
        g_state.vision.rknn_ctx, g_state.vision.io_num.n_output, outputs.data(), nullptr);
    if (ret < 0) return -23;

    float* dest = g_state.img_embed.data();
    const uint32_t n_out = g_state.vision.io_num.n_output;
    if (n_out == 1) {
        std::memcpy(dest, outputs[0].buf, outputs[0].size);
    } else {
        const int n_tok = g_state.vision.model_image_token;
        const int emb_dim = g_state.vision.model_embed_size;
        for (int i = 0; i < n_tok; ++i) {
            for (uint32_t j = 0; j < n_out; ++j) {
                std::memcpy(
                    dest + (static_cast<size_t>(i) * n_out + j) * emb_dim,
                    static_cast<float*>(outputs[j].buf) + static_cast<size_t>(i) * emb_dim,
                    sizeof(float) * emb_dim);
            }
        }
    }

    rknn_outputs_release(g_state.vision.rknn_ctx, n_out, outputs.data());
    return 0;
}

int CopyOutput(const std::string& src, char* out_buf, int out_buf_size) {
    if (!out_buf || out_buf_size <= 0) return -30;
    const size_t max_copy = static_cast<size_t>(out_buf_size - 1);
    const size_t n = std::min(src.size(), max_copy);
    std::memcpy(out_buf, src.data(), n);
    out_buf[n] = '\0';
    return 0;
}

void ApplySystemTemplate(const char* system_prompt) {
    std::string sys_text = (system_prompt && system_prompt[0] != '\0')
                               ? std::string(system_prompt)
                               : std::string("You are Gigi, a friendly English-speaking social robot.");
    std::string sys_block = "<|im_start|>system\n" + sys_text + "<|im_end|>\n";
    rkllm_set_chat_template(
        g_state.llm_handle,
        sys_block.c_str(),
        "<|im_start|>user\n",
        "<|im_end|>\n<|im_start|>assistant\n");
}

}  // namespace

extern "C" {

void gigi_vlm_destroy() {
    std::lock_guard<std::mutex> lock(g_state.call_mutex);
    if (g_state.vision.input_attrs) {
        std::free(g_state.vision.input_attrs);
        g_state.vision.input_attrs = nullptr;
    }
    if (g_state.vision.output_attrs) {
        std::free(g_state.vision.output_attrs);
        g_state.vision.output_attrs = nullptr;
    }
    if (g_state.vision.rknn_ctx != 0) {
        rknn_destroy(g_state.vision.rknn_ctx);
        g_state.vision.rknn_ctx = 0;
    }
    g_state.img_embed.clear();
    if (g_state.llm_handle != nullptr) {
        rkllm_destroy(g_state.llm_handle);
        g_state.llm_handle = nullptr;
    }
}

int gigi_vlm_init(
    const char* vision_rknn_path,
    const char* llm_rkllm_path,
    int max_new_tokens,
    int max_context_len) {
    if (!vision_rknn_path || !llm_rkllm_path) return -1;

    gigi_vlm_destroy();

    std::lock_guard<std::mutex> lock(g_state.call_mutex);

    RKLLMParam param = rkllm_createDefaultParam();
    param.model_path = llm_rkllm_path;
    param.max_new_tokens = (max_new_tokens > 0) ? max_new_tokens : 256;
    param.max_context_len = (max_context_len > 0) ? max_context_len : 2048;
    param.n_keep = std::min(param.max_context_len / 2, 512);
    param.top_k = 1;
    param.top_p = 0.9f;
    param.temperature = 0.7f;
    param.skip_special_token = true;
    param.extend_param.base_domain_id = 1;
    param.extend_param.enabled_cpus_num = 4;
    param.extend_param.enabled_cpus_mask = CPU4 | CPU5 | CPU6 | CPU7;

    RKLLMCallback cb{};
    cb.result_callback = ResultCallback;
    cb.result_userdata = &g_state;

    int ret = rkllm_init(&g_state.llm_handle, &param, &cb);
    if (ret != 0 || g_state.llm_handle == nullptr) {
        g_state.llm_handle = nullptr;
        return -2;
    }

    ApplySystemTemplate("You are Gigi, a friendly English-speaking social robot.");

    ret = InitVisionEncoder(vision_rknn_path);
    if (ret != 0) {
        rkllm_destroy(g_state.llm_handle);
        g_state.llm_handle = nullptr;
        return ret;
    }
    return 0;
}

int gigi_vlm_infer_text(
    const char* system_prompt,
    const char* user_prompt,
    char* out_buf,
    int out_buf_size) {
    std::lock_guard<std::mutex> lock(g_state.call_mutex);
    if (!g_state.llm_handle || !user_prompt) return -1;

    rkllm_clear_kv_cache(g_state.llm_handle, 0, nullptr, nullptr);
    ApplySystemTemplate(system_prompt);

    {
        std::lock_guard<std::mutex> lk(g_state.resp_mutex);
        g_state.resp_buffer.clear();
        g_state.resp_ready = false;
        g_state.resp_error = false;
    }

    RKLLMInput input{};
    input.role = "user";
    input.enable_thinking = false;
    input.input_type = RKLLM_INPUT_PROMPT;
    input.prompt_input = user_prompt;

    RKLLMInferParam infer_param{};
    infer_param.mode = RKLLM_INFER_GENERATE;
    infer_param.keep_history = 0;

    int ret = rkllm_run(g_state.llm_handle, &input, &infer_param, &g_state);
    if (ret != 0) return -3;

    std::unique_lock<std::mutex> lk(g_state.resp_mutex);
    g_state.resp_cv.wait(lk, [] { return g_state.resp_ready; });
    if (g_state.resp_error) return -4;

    return CopyOutput(g_state.resp_buffer, out_buf, out_buf_size);
}

int gigi_vlm_infer_image(
    const char* system_prompt,
    const char* user_prompt,
    const unsigned char* jpeg_bytes,
    int jpeg_len,
    char* out_buf,
    int out_buf_size) {
    std::lock_guard<std::mutex> lock(g_state.call_mutex);
    if (!g_state.llm_handle || !user_prompt || !jpeg_bytes || jpeg_len <= 0) return -1;

    std::vector<uchar> raw(jpeg_bytes, jpeg_bytes + jpeg_len);
    cv::Mat img = cv::imdecode(raw, cv::IMREAD_COLOR);
    if (img.empty()) return -5;

    int enc_ret = EncodeImageToEmbed(img);
    if (enc_ret != 0) return enc_ret;

    rkllm_clear_kv_cache(g_state.llm_handle, 0, nullptr, nullptr);
    ApplySystemTemplate(system_prompt);

    std::string prompt_str = user_prompt;
    if (prompt_str.find("<image>") == std::string::npos) {
        prompt_str = "<image>" + prompt_str;
    }

    {
        std::lock_guard<std::mutex> lk(g_state.resp_mutex);
        g_state.resp_buffer.clear();
        g_state.resp_ready = false;
        g_state.resp_error = false;
    }

    RKLLMInput input{};
    input.role = "user";
    input.enable_thinking = false;
    input.input_type = RKLLM_INPUT_MULTIMODAL;
    input.multimodal_input.prompt = const_cast<char*>(prompt_str.c_str());
    input.multimodal_input.image.image_embed = g_state.img_embed.data();
    input.multimodal_input.image.n_image_tokens =
        static_cast<size_t>(g_state.vision.model_image_token);
    input.multimodal_input.image.n_image = 1;
    input.multimodal_input.image.image_height =
        static_cast<size_t>(g_state.vision.model_height);
    input.multimodal_input.image.image_width =
        static_cast<size_t>(g_state.vision.model_width);
    input.multimodal_input.image.image_start = "<|vision_start|>";
    input.multimodal_input.image.image_end = "<|vision_end|>";
    input.multimodal_input.image.image_content = "<|image_pad|>";

    RKLLMInferParam infer_param{};
    infer_param.mode = RKLLM_INFER_GENERATE;
    infer_param.keep_history = 0;

    int ret = rkllm_run(g_state.llm_handle, &input, &infer_param, &g_state);
    if (ret != 0) return -3;

    std::unique_lock<std::mutex> lk(g_state.resp_mutex);
    g_state.resp_cv.wait(lk, [] { return g_state.resp_ready; });
    if (g_state.resp_error) return -4;

    return CopyOutput(g_state.resp_buffer, out_buf, out_buf_size);
}

}  // extern "C"
