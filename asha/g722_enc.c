/* Low-latency raw G.722 encoder: s16le mono 16 kHz frames on stdin -> 160-byte
 * G.722 frames on stdout.  Reads exactly one 20 ms frame (320 samples / 640
 * bytes) at a time and writes each encoded frame immediately, avoiding ffmpeg
 * pipe buffering latency. */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <libavcodec/avcodec.h>
#include <libavutil/channel_layout.h>
#include <libavutil/frame.h>

static int read_full(int fd, void *buf, size_t n) {
    uint8_t *p = buf;
    while (n) {
        ssize_t r = read(fd, p, n);
        if (r == 0) return 0;
        if (r < 0) { if (errno == EINTR) continue; return -1; }
        p += r; n -= (size_t)r;
    }
    return 1;
}

static int write_full(int fd, const void *buf, size_t n) {
    const uint8_t *p = buf;
    while (n) {
        ssize_t r = write(fd, p, n);
        if (r < 0) { if (errno == EINTR) continue; return -1; }
        p += r; n -= (size_t)r;
    }
    return 0;
}

int main(void) {
    const AVCodec *codec = avcodec_find_encoder(AV_CODEC_ID_ADPCM_G722);
    if (!codec) { fprintf(stderr, "g722 encoder not found\n"); return 1; }
    AVCodecContext *ctx = avcodec_alloc_context3(codec);
    if (!ctx) return 1;
    ctx->sample_fmt = AV_SAMPLE_FMT_S16;
    ctx->sample_rate = 16000;
    ctx->ch_layout.order = AV_CHANNEL_ORDER_NATIVE;
    ctx->ch_layout.nb_channels = 1;
    ctx->ch_layout.u.mask = AV_CH_LAYOUT_MONO;
    ctx->bit_rate = 64000;
    if (avcodec_open2(ctx, codec, NULL) < 0) { fprintf(stderr, "open failed\n"); return 1; }
    int nb = ctx->frame_size > 0 ? ctx->frame_size : 320;
    if (nb != 320) fprintf(stderr, "note: frame_size=%d\n", nb);
    AVFrame *frame = av_frame_alloc();
    frame->nb_samples = nb;
    frame->format = ctx->sample_fmt;
    av_channel_layout_copy(&frame->ch_layout, &ctx->ch_layout);
    if (av_frame_get_buffer(frame, 0) < 0) return 1;
    AVPacket *pkt = av_packet_alloc();
    int64_t pts = 0;
    for (;;) {
        if (read_full(0, frame->data[0], (size_t)nb * 2) <= 0) break;
        frame->pts = pts++;
        if (avcodec_send_frame(ctx, frame) < 0) break;
        while (avcodec_receive_packet(ctx, pkt) == 0) {
            if (write_full(1, pkt->data, pkt->size) < 0) return 1;
            av_packet_unref(pkt);
        }
    }
    avcodec_send_frame(ctx, NULL);
    while (avcodec_receive_packet(ctx, pkt) == 0) {
        if (write_full(1, pkt->data, pkt->size) < 0) return 1;
        av_packet_unref(pkt);
    }
    av_packet_free(&pkt);
    av_frame_free(&frame);
    avcodec_free_context(&ctx);
    return 0;
}
