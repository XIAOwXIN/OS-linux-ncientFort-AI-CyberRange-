"""SandboxSpec tmpfs 支持：真实靶场服务需要可写 /tmp。

风险：服务运行时写 KEYS_ROOT=/tmp/keys，--read-only 下直接 OSError 退出。
失败响应：检查 SandboxSpec.tmpfs 与 docker_args 的 --tmpfs 参数；
不得用关闭 read_only 绕过。
"""
import unittest

from engine.c2_sandbox import SandboxSpec

IMAGE = "registry/x@sha256:" + "a" * 64


class SandboxTmpfsTest(unittest.TestCase):
    def test_tmpfs_is_rendered(self):
        spec = SandboxSpec(image=IMAGE, container_name="c", command=[],
                           use_image_cmd=True, tmpfs={"/tmp": "size=16m"})
        args = spec.docker_args()
        self.assertIn("--tmpfs", args)
        self.assertIn("/tmp:size=16m", args)

    def test_no_tmpfs_by_default(self):
        spec = SandboxSpec(image=IMAGE, container_name="c", command=[],
                           use_image_cmd=True)
        self.assertNotIn("--tmpfs", spec.docker_args())

    def test_tmpfs_must_be_dict(self):
        with self.assertRaises(ValueError):
            SandboxSpec(image=IMAGE, container_name="c", command=[],
                        use_image_cmd=True, tmpfs=["/tmp"])

    def test_tmpfs_key_must_be_absolute(self):
        with self.assertRaises(ValueError):
            SandboxSpec(image=IMAGE, container_name="c", command=[],
                        use_image_cmd=True, tmpfs={"tmp": "size=16m"})


if __name__ == "__main__":
    unittest.main()
