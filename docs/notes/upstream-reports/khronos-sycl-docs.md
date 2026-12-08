# KhronosGroup/SYCL-Docs — host placement for `sycl_khr_virtual_mem`'s physical memory (2026-12-06)

*For the filer. A COMMENT on the open pull request #1092, "[KHR]
sycl_khr_virtual_mem" (opened 2026-11-20, last commit 2026-12-04, one review
so far, by koparasy on 2026-11-23). The draft's `physical_mem` "allocates
`numBytes` of physical memory on `syclDevice`" and takes properties, but it
defines none. Nobody on the pull request has asked for host placement
(read 2026-12-06). Post this first. The intel/llvm feature request
(intel-llvm.md) links it. Why we need it: docs/notes/qwen4.md, "The engine's
part: A that keeps paging". Without it the engine reaches Level Zero through
`get_native` (staged 0054, `ggml_sycl_host_physical_mem`). The
standard extension is being written now, so this is the time for the
property to go in.*

<!-- comment:KhronosGroup/SYCL-Docs#1092 -->
A request for the physical-memory properties: could `sycl_khr_virtual_mem` define a property that places a `physical_mem` in **host** memory, mapped into a reserved range like device physical memory?

**The case.** Several processes share one GPU. One of them needs more device memory than is free. If it allocates anyway, the kernel driver makes room by evicting other processes' buffers. On an Intel Arc Pro B70 (xe, Linux 6.18) the eviction of a process whose kernels were running waited on its jobs. The job timeout fired and the GT was reset, and every process on the card lost its device. The alternative is for the process to put what does not fit in host memory itself, and to bring it back when room appears. With virtual memory this keeps one range:
- the pieces the device has room for are device physical memory;
- the rest is host physical memory mapped into the same range, which the device reads over the bus;
- a piece moves back by being copied into new device physical memory, which is then mapped at the same address.

Code that addresses the buffer by offset never notices. USM cannot do this: `malloc_host` memory lives at other addresses.

**Every backend already offers it.**
- Level Zero: `zePhysicalMemCreate` with `ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST` (API 1.11), then `zeVirtualMemMap`.
- CUDA: `cuMemCreate` with `CUmemLocation::type = CU_MEM_LOCATION_TYPE_HOST_NUMA`, and `CU_MEM_LOCATION_TYPE_HOST` in CUDA 13.1.
- HIP: `hipMemCreate` with `hipMemLocationTypeHost`.

Today the only way to do this in SYCL is backend interop (`get_native` plus Level Zero calls into a range that `reserve_virtual_mem` reserved). That works on one backend only and steps outside SYCL's error model.

**A possible shape.**

```c++
namespace sycl::khr {
struct allocate_on_host {
  allocate_on_host(bool enable = true);
};
} // namespace sycl::khr
```

- With the property, the `physical_mem` constructor allocates `numBytes` of host physical memory for `syclDevice` instead of device memory. The granularity precondition stays as it is.
- Once mapped, the range is accessible exactly as now, "like a pointer to device USM memory"; only where the bytes live differs. That may also bear on the review question of which devices can access the pointer.
- An aspect, for example `aspect::khr_virtual_mem_host`, says whether a device supports it. Without the aspect, the constructor throws `errc::feature_not_supported`. When host memory runs out it throws `errc::memory_allocation`, as for device memory.

If this is out of scope for the first version, a sentence saying that a later property may choose the physical memory's location would let implementations add it as an extension without a conflict.
<!-- /comment -->
