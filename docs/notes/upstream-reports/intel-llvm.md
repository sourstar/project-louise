# intel/llvm — `physical_mem` in host memory for `sycl_ext_oneapi_virtual_mem` (2026-12-06)

*For the filer. A feature request. Use the "Feature request" form and paste
each bold heading's text into the field of the same name. File the comment on
KhronosGroup/SYCL-Docs #1092 first (khronos-sycl-docs.md), which this issue
links.*

*Checked on 2026-12-06 against the `sycl` branch:*
- *the extension's spec: "This will allocate `numBytes` of physical memory on
  the device";*
- *`physical_mem.hpp`: its one property is `enable_ipc`;*
- *Unified Runtime's `ur_api.h`: `ur_physical_mem_flag_t` holds only
  `UR_PHYSICAL_MEM_FLAG_ENABLE_IPC`;*
- *the Level Zero adapter's `physical_mem.cpp`: physical memory is created
  with flags 0, or with the IPC export only.*

*No issue or PR asks for host placement. Searched intel/llvm,
oneapi-src/unified-runtime, KhronosGroup/SYCL-Docs, level-zero-spec and
intel/compute-runtime. Why we need it: docs/notes/qwen4.md, "The engine's
part: A that keeps paging". What we run meanwhile: staged 0054,
`ggml_sycl_host_physical_mem`, described below under the alternatives
without naming us.*

<!-- issue:sycl-host-physical-mem -->
[SYCL] sycl_ext_oneapi_virtual_mem: a property to allocate physical_mem in host memory (Level Zero, CUDA and HIP all offer it)

**Is your feature request related to a problem? Please describe.**

`physical_mem` cannot be host memory. The extension's spec says the constructor "will allocate `numBytes` of physical memory on the device". Its one property is `enable_ipc`. Unified Runtime's `ur_physical_mem_flag_t` has `UR_PHYSICAL_MEM_FLAG_ENABLE_IPC` alone, and the Level Zero adapter creates physical memory with no host flag. Checked on the `sycl` branch on 2026-12-06; the compiler in use is oneAPI DPC++ 2025.3, with Level Zero loader 1.27 (API 1.15) and compute-runtime 26.40.

The case: several processes share one GPU, an Intel Arc Pro B70 on the xe kernel driver, Linux 6.18. One process needs more device memory than is free. Today it has two choices.

- **Allocate anyway** and let the kernel driver evict memory to make room. The driver evicts any process's buffers, including those of a process whose kernels are running. The eviction then waits on that process's jobs, the job timeout fires and the GT is reset: every process on the card loses its device (`UR_RESULT_ERROR_DEVICE_LOST`).
- **Put what does not fit in host memory itself.** With USM that means separate allocations at other addresses (`malloc_host`). Code that addresses one buffer by offset breaks, and moving a part back to the device later changes its address.

Virtual memory solves this by keeping one range:
- the pieces the device has room for are device physical memory;
- the rest is host physical memory mapped into the same range, which the device reads over the bus;
- when room appears, a piece moves back: it is copied into new device physical memory, the host piece is unmapped, and the device piece is mapped at the same address.

Nothing else changes, and no process waits on another's jobs. Only the host physical memory is missing from SYCL:

```c++
namespace syclex = sycl::ext::oneapi::experimental;
std::uintptr_t base = syclex::reserve_virtual_mem(total, ctx);
// the device has room for on_dev bytes (a multiple of the granularity)
syclex::physical_mem dev_part(dev, ctx, on_dev);
dev_part.map(base, on_dev, syclex::address_access_mode::read_write);
// the rest: not expressible in SYCL today
syclex::physical_mem host_part(dev, ctx, total - on_dev,
                               syclex::properties{syclex::allocate_on_host{}});
host_part.map(base + on_dev, total - on_dev, syclex::address_access_mode::read_write);
```

Every backend SYCL targets already has the call:
- **Level Zero:** `zePhysicalMemCreate` with `ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST` (API 1.11), mapped by `zeVirtualMemMap`.
- **CUDA:** `cuMemCreate` with `CUmemLocation::type = CU_MEM_LOCATION_TYPE_HOST_NUMA`, and `CU_MEM_LOCATION_TYPE_HOST` in CUDA 13.1.
- **HIP:** `hipMemCreate` with `hipMemLocationTypeHost`.

**Describe the solution you would like.**

A property of `physical_mem`, made like `enable_ipc`:

```c++
namespace sycl::ext::oneapi::experimental {
struct allocate_on_host {
  allocate_on_host(bool enable = true);
};
using allocate_on_host_key = allocate_on_host;
} // namespace sycl::ext::oneapi::experimental
```

- **What it allocates.** With the property, the constructor allocates `numBytes` of host physical memory for `syclDevice` instead of device memory. `numBytes` keeps the granularity rule. Once mapped, the range is accessible as it is now, from the device; only where the bytes live differs.
- **Support and errors.** A device aspect, for example `aspect::ext_oneapi_virtual_mem_host`, says whether a device supports it; without it the constructor throws `errc::feature_not_supported`, as `enable_ipc` does without `aspect::ext_oneapi_ipc_physical_memory`. When host memory runs out it throws `errc::memory_allocation`, as for device memory. Combining it with `enable_ipc` can be refused at first.
- **Unified Runtime.** A flag in `ur_physical_mem_flag_t` (for example `UR_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST`) and a device query. The adapters map them to the three calls above.

The standard virtual memory extension is being drafted (KhronosGroup/SYCL-Docs#1092); the same property is asked for there, so that the two stay aligned.

**Describe alternatives you have considered.**

- **Backend interop, which we run today.** We take `sycl::get_native<sycl::backend::ext_oneapi_level_zero>` of the context and the device, call `zePhysicalMemCreate` with the host flag, and call `zeVirtualMemMap` into the range that `reserve_virtual_mem` reserved. SYCL's `unmap` unmaps it, since it passes the range to `zeVirtualMemUnmap` as it is. We wrap this in a small class with `physical_mem`'s interface, so it can be replaced once SYCL has the property. Its drawbacks:
  - it works on Level Zero only;
  - it relies on SYCL's reservation and Level Zero sharing a context and an address space, which no spec states;
  - Level Zero results have to be turned into `errc` by hand.
- **USM host memory for the overflow.** It lives at other addresses, so a buffer is no longer one range, and moving a part back changes its address.
- **USM shared memory.** The driver migrates its pages on demand, which under memory pressure is the same driver eviction.
- **Letting the driver overcommit device memory.** That leads to the reset above.

**Additional context.**

No existing issue or PR asks for this (searched intel/llvm, oneapi-src/unified-runtime, KhronosGroup/SYCL-Docs, level-zero-spec and intel/compute-runtime on 2026-12-06). The IPC work (#21949, #22113, #22115) added the property path in `physical_mem` and in Unified Runtime's `ur_physical_mem_properties_t` that this would reuse.
<!-- /issue -->
