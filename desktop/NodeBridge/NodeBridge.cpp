#include "NodeBridge.h"
#include <node.h>

int LoungeRunNode(int argc, const char* const* argv, void (*receiver)(const char*)) {
    const std::vector<std::string> arguments(argv, argv + argc);
    auto initialization = node::InitializeOncePerProcess(arguments, {
        node::ProcessInitializationFlags::kNoInitializeV8,
        node::ProcessInitializationFlags::kNoInitializeNodeV8Platform
    });
    for (const auto& error : initialization->errors()) fprintf(stderr, "%s\n", error.c_str());
    if (initialization->early_return()) return initialization->exit_code();

    auto platform = node::MultiIsolatePlatform::Create(4);
    v8::V8::InitializePlatform(platform.get());
    v8::V8::Initialize();
    int exitCode = 1;
    bool explicitlyStopped = false;
    {
        std::vector<std::string> errors;
        auto setup = node::CommonEnvironmentSetup::Create(platform.get(), &errors,
            initialization->args(), initialization->exec_args());
        for (const auto& error : errors) fprintf(stderr, "%s\n", error.c_str());
        if (setup) {
            auto isolate = setup->isolate();
            v8::Locker locker(isolate);
            v8::Isolate::Scope isolateScope(isolate);
            v8::HandleScope handleScope(isolate);
            v8::Context::Scope contextScope(setup->context());
            auto callback = v8::Function::New(setup->context(), [](const v8::FunctionCallbackInfo<v8::Value>& call) {
                if (call.Length() != 1 || !call[0]->IsString()) return;
                auto external = call.Data().As<v8::External>();
#if V8_MAJOR_VERSION >= 14
                auto* receiver = static_cast<void (**)(const char*)>(external->Value(v8::kExternalPointerTypeTagDefault));
#else
                auto* receiver = static_cast<void (**)(const char*)>(external->Value());
#endif
                v8::String::Utf8Value message(call.GetIsolate(), call[0]);
                if (*message) (*receiver)(*message);
            },
#if V8_MAJOR_VERSION >= 14
            v8::External::New(isolate, &receiver, v8::kExternalPointerTypeTagDefault)
#else
            v8::External::New(isolate, &receiver)
#endif
            ).ToLocalChecked();
            auto global = setup->context()->Global();
            global->Set(setup->context(), v8::String::NewFromUtf8Literal(isolate, "loungeDesktop"), callback).Check();
            node::SetProcessExitHandler(setup->env(), [&](node::Environment* env, int code) {
                exitCode = code;
                explicitlyStopped = true;
                node::Stop(env);
            });
            if (!node::LoadEnvironment(setup->env(),
                "require('node:module').createRequire(process.argv[1])(process.argv[1]);").IsEmpty()) {
                const int loopCode = node::SpinEventLoop(setup->env()).FromMaybe(1);
                if (!explicitlyStopped) exitCode = loopCode;
            }
            if (!explicitlyStopped) node::Stop(setup->env());
        }
    }
    v8::V8::Dispose();
    v8::V8::DisposePlatform();
    node::TearDownOncePerProcess();
    return exitCode;
}
