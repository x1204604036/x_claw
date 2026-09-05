import unittest


class RuntimeLifecycleTest(unittest.TestCase):
    def tearDown(self) -> None:
        try:
            from x_claw.runtime import reset
        except ImportError:
            return
        reset()

    def test_runtime_api_does_not_expose_lazy_proxy(self) -> None:
        import x_claw.runtime as runtime

        self.assertFalse(hasattr(runtime, "LazyProxy"))

    def test_configure_after_domain_resolution_requires_reset(self) -> None:
        from x_claw.runtime import (
            RuntimeAlreadyInitialized,
            configure,
            resolve_domain,
        )

        configure("first.toml")
        resolve_domain("example", lambda settings: settings.config_path)

        with self.assertRaises(RuntimeAlreadyInitialized):
            configure("second.toml")

    def test_failed_domain_resolution_is_not_cached(self) -> None:
        from x_claw.runtime import resolve_domain

        attempts = []

        def build(settings):
            attempts.append(settings)
            if len(attempts) == 1:
                raise ValueError("temporary failure")
            return "ready"

        with self.assertRaisesRegex(ValueError, "temporary failure"):
            resolve_domain("unstable", build)

        self.assertEqual(resolve_domain("unstable", build), "ready")
        self.assertEqual(len(attempts), 2)


if __name__ == "__main__":
    unittest.main()
