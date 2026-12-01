#pragma once

#ifdef __cplusplus
extern "C" {
#endif

// Runs Node on the caller's worker thread. The receiver must copy the message
// before returning and dispatch any AppKit work to the main thread.
int LoungeRunNode(int argc, const char* const* argv, void (*receiver)(const char*));

#ifdef __cplusplus
}
#endif
