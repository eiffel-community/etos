// Copyright Axis Communications AB.
//
// For a full list of individual contributors, please see the commit history.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//	http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
package jobs

import (
	"context"
	"strings"
	"testing"

	"github.com/go-logr/logr/funcr"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/log"
)

// TestTerminationLogDoesNotLogPodSpec verifies that reading the termination-log does not log
// the pod spec, which may contain secrets in environment variables.
func TestTerminationLogDoesNotLogPodSpec(t *testing.T) {
	const secret = "not-a-real-password"
	var output strings.Builder
	logger := funcr.New(func(prefix, args string) {
		output.WriteString(args + "\n")
	}, funcr.Options{})
	ctx := log.IntoContext(context.Background(), logger)

	pod := &corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{Name: "provider-pod", Namespace: "etos"},
		Spec: corev1.PodSpec{Containers: []corev1.Container{{
			Name: "provider",
			Env:  []corev1.EnvVar{{Name: "RABBITMQ_PASSWORD", Value: secret}},
		}}},
		Status: corev1.PodStatus{ContainerStatuses: []corev1.ContainerStatus{{
			Name: "provider",
			State: corev1.ContainerState{Terminated: &corev1.ContainerStateTerminated{
				Message: `{"conclusion":"Successful"}`,
			}},
		}}},
	}

	if _, err := terminationLog(ctx, pod, "provider"); err != nil {
		t.Fatalf("terminationLog returned an error: %v", err)
	}
	if strings.Contains(output.String(), secret) {
		t.Fatalf("log output contains an environment variable value from the pod spec:\n%s", output.String())
	}
	if !strings.Contains(output.String(), "provider-pod") {
		t.Fatalf("log output does not identify the pod:\n%s", output.String())
	}
}
