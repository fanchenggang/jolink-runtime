package net.jolink.runtime.test;

import org.junit.runner.Description;
import org.junit.runner.notification.Failure;
import org.junit.runner.notification.RunListener;

/** Loaded only in a project running JUnit 4. */
public final class JUnit4Outcomes extends RunListener {
    private static String key(Description test) {
        return test.getClassName() + "#" + test.getMethodName();
    }
    @Override public void testStarted(Description test) { TestRunner.started(key(test)); }
    @Override public void testFinished(Description test) {
        TestRunner.finished(key(test));
        // An assumption violation also emits testFinished; retain its skipped outcome.
        if (!skipped.remove(test)) TestRunner.outcome(key(test), "passed");
    }
    private final java.util.Set<Description> skipped = new java.util.HashSet<>();
    @Override public void testAssumptionFailure(Failure failure) {
        skipped.add(failure.getDescription());
        TestRunner.outcome(key(failure.getDescription()), "skipped");
    }
    @Override public void testIgnored(Description test) { TestRunner.outcome(key(test), "skipped"); }
    @Override public void testFailure(Failure failure) { TestRunner.outcome(key(failure.getDescription()), "failed"); }
}
